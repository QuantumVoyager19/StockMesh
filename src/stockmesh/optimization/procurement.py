import logging
from dataclasses import replace
from datetime import date
from decimal import Decimal
from time import perf_counter

from stockmesh.optimization.allocation_schemas import AllocationResult
from stockmesh.optimization.procurement_matching import (
    match_suppliers, prepare_demands, ticks, transfer_landed_paise, units,
)
from stockmesh.optimization.procurement_plan import Plan, validate_plan
from stockmesh.optimization.procurement_schemas import (
    DirectComparison, ProcurementCost, ProcurementIssue, ProcurementRequest,
    ProcurementResult, ProcurementShortage, ShopProcurement,
)
from stockmesh.optimization.procurement_solver import Outcome, ProcurementModel, SolveSession


logger = logging.getLogger(__name__)


def plan_procurement(network, allocation: AllocationResult, request: ProcurementRequest, *, today=None):
    started = perf_counter()
    session = SolveSession(started + request.time_limit_seconds, request.random_seed)
    today = today or date.today()
    demands, budgets, cash, incoming, issues = prepare_demands(network, allocation, request, today)
    offers, rejected = match_suppliers(demands, request, today)
    issues.extend(rejected)
    outcome = Outcome("UNKNOWN")
    empty = Plan([], {}, {}, {}, {})
    plan, comparisons, direct = empty, {}, None
    late_transfer = False
    requirements = {rule.shop_product_id: rule for rule in request.requirements}
    for transfer in allocation.allocations:
        key = transfer.receiver.shop_product_id
        rule = requirements.get(key)
        arrival = transfer.expected_arrival_date
        if arrival is None:
            issues.append(ProcurementIssue(shop_product_id=key, reason="proposed_transfer_arrival_unverified"))
        elif rule is not None and arrival > rule.deadline:
            late_transfer = True
            issues.append(ProcurementIssue(shop_product_id=key, reason="proposed_transfer_after_procurement_deadline"))
    try:
        if allocation.status not in {"OPTIMAL", "FEASIBLE"}:
            issues.append(ProcurementIssue(reason="phase_2_plan_unavailable"))
            outcome = Outcome(allocation.status)
        elif late_transfer or any(issue.reason.startswith("proposed_transfers_exceed_budget:") for issue in issues):
            outcome = Outcome("INFEASIBLE")
        elif not offers:
            outcome = Outcome("OPTIMAL", message="no_eligible_supplier_edges")
        else:
            outcome, plan, comparisons = _optimize(
                offers, demands, budgets, cash, request, session, issues, empty
            )
        if request.compare_direct_wholesale:
            direct = DirectComparison(status="sequential_plan_unavailable")
            if outcome.status in {"FEASIBLE", "OPTIMAL"}:
                try:
                    direct = _compare_direct(allocation, plan, demands, budgets, request, session, today)
                except Exception:
                    logger.exception("Direct wholesale comparison failed")
                    direct = DirectComparison(status="comparison_error")
    except ValueError as error:
        outcome = Outcome("MODEL_INVALID", message=str(error))
        plan, comparisons = empty, {}
        if request.compare_direct_wholesale:
            direct = DirectComparison(status="sequential_plan_unavailable")
    except Exception as error:
        logger.exception("Procurement solver failed")
        outcome = Outcome("ERROR", message=f"solver_exception:{type(error).__name__}")
        plan, comparisons = empty, {}
        if request.compare_direct_wholesale:
            direct = DirectComparison(status="sequential_plan_unavailable")
    if outcome.message:
        issues.append(ProcurementIssue(reason=outcome.message))
    if outcome.status in {"FEASIBLE", "OPTIMAL"}:
        for key in sorted({offer.key[1] for offer in offers}):
            if plan.purchased.get(key, 0) < demands[key].ticks_needed:
                issues.append(ProcurementIssue(
                    shop_product_id=key, reason="remaining_under_procurement_constraints",
                ))

    shops = [_shop_result(plan, shop, comparisons.get(shop, ("unavailable", None)))
             for shop in sorted(plan.cost_by_shop)]
    total_individual = (
        sum(item.individual_landed_paise for item in shops)
        if shops and all(item.individual_landed_paise is not None for item in shops) else None
    )
    landed = plan.cost.landed
    return ProcurementResult(
        status=outcome.status, primary_status=outcome.primary, secondary_status=outcome.secondary,
        allocation_status=allocation.status, execution_time_ms=(perf_counter() - started) * 1000,
        solver_time_ms=session.solver_time_ms,
        orders=plan.orders, shops=shops, shortages=_shortages(allocation, plan, incoming),
        cost=plan.cost, landed_paise=landed,
        total_individual_paise=total_individual,
        total_savings_paise=None if total_individual is None else total_individual - landed,
        total_savings_percent=_savings_percent(total_individual, landed),
        direct_comparison=direct, diagnostics=issues,
        demo_only=any(balance.snapshot.data_provenance != "merchant" for balance in allocation.shortages)
        or any(order.supplier_provenance == "synthetic" for order in plan.orders),
        conditional_on_proposed_transfers=bool(allocation.allocations),
    )


def _optimize(offers, demands, budgets, cash, request, session, issues, empty, *, targets=None):
    individual = request.mode == "individual"
    model = ProcurementModel(
        offers, demands, budgets, cash, basis=request.shared_cost_basis,
        individual=individual, targets=targets,
    )
    cache = {}
    while True:
        outcome = session.run(model, exact_basket=targets is not None)
        if outcome.quantities is None:
            return outcome, empty, {}
        plan = _checked_plan(outcome, offers, demands, budgets, cash, request, individual, targets)
        comparisons = {}
        reject = False
        for shop, cost in sorted(plan.cost_by_shop.items()):
            basket = {
                key: amount for key, amount in plan.purchased.items()
                if demands[key].balance.snapshot.shop_id == shop
            }
            if individual:
                comparisons[shop] = ("individual_mode", None)
                continue
            cache_key = shop, tuple(sorted(basket.items()))
            if cache_key not in cache:
                cache[cache_key] = _individual(offers, demands, budgets, cash, request, session, basket)
            status, alternative = cache[cache_key]
            comparisons[shop] = (status, alternative)
            worse = alternative is not None and cost.landed > alternative
            unverified = status not in {"OPTIMAL", "INFEASIBLE"}
            if worse or unverified:
                issue = "collective_basket_cost_exceeds_individual" if worse else "individual_comparison_unverified"
                if request.allow_worse_off:
                    issues.append(ProcurementIssue(reason=f"{issue}:shop:{shop}:approved_policy_override"))
                elif unverified:
                    failure = status if status in {"UNKNOWN", "MODEL_INVALID", "ERROR"} else "UNKNOWN"
                    return Outcome(failure, outcome.primary, outcome.secondary, message=issue), empty, {}
                else:
                    issues.append(ProcurementIssue(reason=f"{issue}:shop:{shop}"))
                    reject = True
        if not reject:
            return outcome, plan, comparisons
        # Eliminate only this complete decision vector. Another supplier split
        # or another basket may meet the default no-worse-off requirement.
        model.exclude(outcome.quantities)


def _checked_plan(outcome, offers, demands, budgets, cash, request, individual, targets=None):
    plan = validate_plan(
        offers, demands, budgets, cash, outcome.quantities,
        basis=request.shared_cost_basis, individual=individual, targets=targets,
    )
    if outcome.cost != plan.cost.landed + sum(plan.holding.values()):
        raise ValueError("solver_and_reconstructed_cost_do_not_reconcile")
    return plan


def _individual(offers, demands, budgets, cash, request, session, basket):
    selected = {key: demands[key] for key in basket}
    chosen = [offer for offer in offers if offer.key[1] in selected]
    model = ProcurementModel(
        chosen, selected, budgets, cash, basis=request.shared_cost_basis,
        individual=True, targets=basket,
    )
    outcome = session.run(model, exact_basket=True)
    if outcome.status != "OPTIMAL":
        return outcome.status, None
    plan = _checked_plan(outcome, chosen, selected, budgets, cash, request, True, basket)
    return outcome.status, plan.cost.landed


def _compare_direct(allocation, plan, demands, budgets, request, session, today):
    if not allocation.allocations:
        return DirectComparison(status="verified_redistribution_basket_unavailable")
    basket = dict(plan.purchased)
    combined = plan.cost.landed
    combined_shop_costs = {shop: cost.landed for shop, cost in plan.cost_by_shop.items()}
    for transfer in allocation.allocations:
        key, shop, arrival = (
            transfer.receiver.shop_product_id, transfer.receiver.shop_id, transfer.expected_arrival_date
        )
        if key not in demands or arrival is None or not today <= arrival <= demands[key].rule.deadline:
            return DirectComparison(status="comparable_transfer_deadline_or_budget_unavailable")
        if transfer.expected_sell_through != demands[key].rule.expected_sell_through:
            return DirectComparison(status="sell_through_assumptions_differ")
        basket[key] = basket.get(key, 0) + ticks(transfer.quantity)
        transfer_cost = transfer_landed_paise(transfer)
        combined += transfer_cost
        combined_shop_costs[shop] = combined_shop_costs.get(shop, 0) + transfer_cost
    if any(cost > budgets[shop].budget_paise for shop, cost in combined_shop_costs.items()):
        return DirectComparison(status="sequential_basket_exceeds_comparison_budget")
    gross = {key: replace(demands[key], needed=demands[key].balance.initial_quantity) for key in basket}
    offers, _ = match_suppliers(gross, request, today)
    full_budget = {shop: budget.budget_paise for shop, budget in budgets.items()}
    outcome, alternative, _ = _optimize(
        offers, gross, budgets, full_budget, request, session,
        [], Plan([], {}, {}, {}, {}), targets=basket,
    )
    if outcome.status != "OPTIMAL":
        return DirectComparison(status=outcome.status, sequential_cost_paise=combined)
    direct_cost = alternative.cost.landed
    return DirectComparison(
        status="OPTIMAL", sequential_cost_paise=combined, direct_wholesale_paise=direct_cost,
        savings_vs_direct_paise=direct_cost - combined,
    )


def _shortages(allocation, plan, incoming):
    result = []
    for balance in allocation.shortages:
        key = balance.snapshot.shop_product_id
        purchased = units(plan.purchased.get(key, 0))
        remaining = balance.remaining_quantity
        result.append(ProcurementShortage(
            snapshot=balance.snapshot, initial_shortage=balance.initial_quantity,
            proposed_transfer_quantity=balance.allocated_quantity,
            remaining_after_proposed_transfers=remaining, procurement_quantity=purchased,
            overstock_quantity=max(Decimal(0), purchased - remaining),
            unfulfilled_quantity=max(Decimal(0), remaining - purchased),
            confirmed_incoming_quantity=incoming.get(key),
        ))
    return result


def _shop_result(plan, shop, comparison):
    status, individual = comparison
    cost = plan.cost_by_shop[shop]
    risk, revenue = plan.holding.get(shop, 0), plan.revenue.get(shop, 0)
    profit = revenue - cost.landed - risk
    return ShopProcurement(
        shop_id=shop, cost=cost, landed_paise=cost.landed, holding_risk_paise=risk,
        expected_retail_revenue_paise=revenue, expected_profit_paise=profit,
        expected_margin=Decimal(profit) / revenue if revenue else None,
        individual_landed_paise=individual,
        savings_paise=individual - cost.landed if individual is not None else None,
        savings_percent=_savings_percent(individual, cost.landed), individual_status=status,
    )


def _savings_percent(individual, collective):
    return Decimal(individual - collective) * 100 / individual if individual else None
