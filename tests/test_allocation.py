from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from stockmesh.optimization import allocation, allocation_solvers
from stockmesh.optimization.allocation_schemas import AllocationRequest
from stockmesh.optimization.allocation_solvers import SolverOutcome


TODAY = date(2026, 12, 9)
SOLVERS = ("greedy", "minimum_cost_flow", "cp_sat")


def shop(key, longitude=0, *, product=1001, supply=0, shortage=0, unit="pack", cost=20):
    return {
        "shop_id": key,
        "shop_product_id": key,
        "canonical_product_id": product,
        "unit": unit,
        "latitude": 0,
        "longitude": longitude,
        "current_stock": Decimal(str(supply)) + 8,
        "reserved_stock": 3,
        "available_stock": Decimal(str(supply)) + 5,
        "transferable_surplus": supply,
        "shortage": shortage,
        "procurement_cost": cost,
        "selling_price": 40,
        "forecast_horizon_days": 7,
        "protection_period_days": 7,
        "forecast_freshness": "fresh",
        "data_age_days": 0,
        "freshness_threshold_days": 2,
        "as_of_date": TODAY.isoformat(),
        "data_provenance": "merchant",
        "actionable": True,
        "transfer_allowed": True,
        "non_actionable_reasons": [],
    }


def request_data(solver, *, fixed=0, variable=1, unit="pack", **options):
    return {
        "policy": {
            "sourcing_radius_km": 4,
            "transfer_quotes": {
                1001: {"unit": unit, "price_per_unit_inr": "27"},
                1002: {"unit": "pack", "price_per_unit_inr": "27"},
            },
            "transport_base_inr": fixed,
            "transport_per_km_inr": 0,
            "platform_fee_rate": "0.01",
            "minimum_supplier_margin": "0.01",
            "minimum_receiver_margin": "0.01",
        },
        "solver": {"name": solver},
        "expected_sell_through": {1001: "0.95", 1002: "0.95"},
        "transport_per_unit_km_inr": variable,
        **options,
    }


def solve(rows, solver="cp_sat", **options):
    request = AllocationRequest.model_validate(request_data(solver, **options))
    return allocation.allocate_inventory({"recommendations": rows}, request, today=TODAY)


@pytest.mark.parametrize("solver", SOLVERS)
@pytest.mark.parametrize(("supplies", "shortages", "fulfilled", "remaining"), [
    ([5], [4, 4], 5, 3),
    ([3, 3], [5], 5, 0),
    ([5, 5], [3], 3, 0),
])
def test_shared_donor_and_receiver_limits(solver, supplies, shortages, fulfilled, remaining):
    rows = [shop(key, supply=amount) for key, amount in enumerate(supplies, 1)]
    rows += [shop(key, shortage=amount) for key, amount in enumerate(shortages, 10)]
    result = solve(rows, solver)
    assert result.status == ("FEASIBLE" if solver == "greedy" else "OPTIMAL")
    assert result.totals.fulfilled_quantity_by_unit == {"pack": fulfilled}
    assert result.totals.unfulfilled_quantity_by_unit == {"pack": remaining}
    assert sum(balance.remaining_quantity for balance in result.remaining_surplus) == (
        sum(supplies) - fulfilled
    )
    for balance in result.shortages + result.remaining_surplus:
        assert 0 <= balance.allocated_quantity <= balance.initial_quantity


@pytest.mark.parametrize("solver", SOLVERS)
def test_independent_products_and_constraints(solver):
    rows = [
        shop(1, supply=6), shop(2, shortage=5),
        shop(3, product=1002, supply=4), shop(4, product=1002, shortage=2),
    ]
    result = solve(rows, solver, product_rules={1001: {"maximum_transfer": 3, "lot_size": 2}})
    assert {item.supplier.canonical_product_id: item.quantity for item in result.allocations} == {
        1001: 2, 1002: 2
    }
    assert all(
        item.supplier.canonical_product_id == item.receiver.canonical_product_id
        for item in result.allocations
    )


@pytest.mark.parametrize("solver", SOLVERS)
def test_fractional_amounts_are_scaled_and_reported(solver):
    rows = [shop(1, supply="1.234", unit="kg"), shop(2, shortage="1.0024", unit="kg")]
    result = solve(rows, solver, unit="kg", product_rules={1001: {"lot_size": "0.005"}})
    item, = result.allocations
    assert item.quantity == Decimal("1")
    assert result.remaining_surplus[0].remaining_quantity == Decimal("0.234")
    assert result.remaining_surplus[0].below_lot_quantity == Decimal("0.004")
    assert result.shortages[0].remaining_quantity == Decimal("0.0024")
    assert result.shortages[0].below_lot_quantity == Decimal("0.0024")


def test_exact_solvers_prioritize_coverage_over_most_profitable_edge():
    rows = [shop(1, 0, supply=4), shop(2, 0.04, supply=4),
            shop(3, 0.01, shortage=4), shop(4, -0.03, shortage=4)]
    greedy, flow, cp = [solve(rows, solver) for solver in SOLVERS]
    assert greedy.totals.fulfilled_quantity_by_unit["pack"] == 4
    for result in (flow, cp):
        assert result.totals.fulfilled_quantity_by_unit["pack"] == 8
        assert {(item.supplier.shop_id, item.receiver.shop_id) for item in result.allocations} == {
            (1, 4), (2, 3)
        }


@pytest.mark.parametrize("solver", ("minimum_cost_flow", "cp_sat"))
def test_secondary_objective_chooses_cheaper_plan_with_same_coverage(solver):
    rows = [
        shop(1, 0.025, supply=4), shop(2, 0, supply=4),
        shop(3, 0.001, shortage=4),
    ]
    result = solve(rows, solver)
    item, = result.allocations
    assert item.supplier.shop_id == 2
    assert result.totals.transport_cost_inr == Decimal("0.44")
    assert result.diagnostics.primary_status == result.diagnostics.secondary_status == "OPTIMAL"


def test_cp_sat_fixed_charge_is_paid_once_and_affects_secondary_objective():
    rows = [shop(1, supply=2), shop(2, supply=4, cost=21), shop(3, shortage=4)]
    greedy = solve(rows, "greedy", fixed=3, variable=0)
    cp = solve(rows, "cp_sat", fixed=3, variable=0)
    assert len(greedy.allocations) == 2
    item, = cp.allocations
    assert item.supplier.shop_id == 2
    assert item.economics.fixed_transport_inr == Decimal(3)
    assert item.economics.platform_fee_inr == Decimal("1.08")
    assert item.economics.expected_incremental_benefit_inr == Decimal("63.92")
    assert cp.totals.expected_incremental_benefit_inr > greedy.totals.expected_incremental_benefit_inr
    assert solve(rows, "minimum_cost_flow", fixed=3).status == "UNSUPPORTED_CONSTRAINTS"


def test_cp_sat_charges_fixed_and_variable_freight_without_double_counting():
    rows = [shop(1, 0, supply=4), shop(2, 0.01, shortage=4)]
    item, = solve(rows, fixed=2, variable=1).allocations
    assert item.economics.expected_retail_revenue_inr == 152  # 4 × ₹40 × 95%
    assert item.economics.fixed_transport_inr == Decimal("2")
    assert item.economics.variable_transport_inr == Decimal("4.44")
    assert item.economics.transport_cost_inr == Decimal("6.44")
    assert item.economics.expected_incremental_benefit_inr == Decimal("64.48")


def test_minimum_shipment_and_independent_absolute_profit_requirements():
    rows = [shop(1, supply=3), shop(2, supply=3), shop(3, shortage=5)]
    result = solve(
        rows, product_rules={1001: {"minimum_transfer": 2}},
        minimum_supplier_profit_inr_by_shop={1: "21"},
        minimum_receiver_profit_inr_by_shop={3: "20"},
    )
    assert len(result.allocations) == 2
    assert next(item for item in result.allocations if item.supplier.shop_id == 1).quantity == 3
    assert all(item.economics.expected_receiver_profit_inr >= 20 for item in result.allocations)
    assert solve(
        rows, "minimum_cost_flow", product_rules={1001: {"minimum_transfer": 3}}
    ).status == "UNSUPPORTED_CONSTRAINTS"
    assert solve(
        rows, product_rules={1001: {"minimum_transfer": 3}}
    ).totals.fulfilled_quantity_by_unit["pack"] == 3


def test_no_matches_missing_parameters_and_expected_loss():
    rows = [shop(1, supply=4), shop(2, shortage=4)]
    invalid = request_data("cp_sat")
    del invalid["transport_per_unit_km_inr"]
    with pytest.raises(ValidationError, match="transport_per_unit_km_inr"):
        AllocationRequest.model_validate(invalid)
    missing = request_data("cp_sat")
    missing["policy"]["transfer_quotes"] = {}
    result = allocation.allocate_inventory(
        {"recommendations": rows}, AllocationRequest.model_validate(missing), today=TODAY
    )
    assert result.diagnostics.rejected_candidates[0].reasons == ["missing_transfer_price"]
    result = solve(rows, expected_sell_through={})
    assert result.diagnostics.rejected_candidates[0].reasons == ["missing_expected_sell_through"]
    result = solve(rows, expected_sell_through={1001: "0.5"})
    assert result.diagnostics.rejected_candidates[0].reasons == ["profit_requirements_unattainable"]
    assert result.shortages[0].remaining_quantity == 4
    assert solve([shop(2, shortage=4)]).diagnostics.messages == ["no_eligible_edges"]


def test_stale_invalid_stock_and_invalid_lot_are_rejected():
    stale = shop(1, supply=4)
    stale["as_of_date"] = (TODAY - timedelta(days=3)).isoformat()
    broken = shop(2, supply=4)
    broken["reserved_stock"] = 100
    result = solve([stale, broken, shop(3, shortage=4)])
    assert not result.allocations
    assert "forecast_not_fresh" in result.diagnostics.rejected_rows[0].reasons
    assert "unsafe_stock_quantities" in result.diagnostics.rejected_rows[1].reasons
    result = solve([shop(1, supply=4), shop(3, shortage=4)], product_rules={1001: {"lot_size": "0.5"}})
    assert result.diagnostics.rejected_candidates[0].reasons == [
        "invalid_lot_size_for_indivisible_unit"
    ]


def test_delivery_and_expiry_are_enforced_when_supplied_or_required():
    rows = [shop(1, supply=4), shop(2, shortage=4)]
    rule = {1001: {"require_delivery_window": True, "require_expiry": True}}
    window = {
        "supplying_shop_product_id": 1,
        "receiving_shop_product_id": 2,
        "transit_days": 2,
        "latest_arrival_date": TODAY + timedelta(days=1),
        "expiry_date": TODAY + timedelta(days=2),
    }
    result = solve(rows, product_rules=rule)
    assert result.diagnostics.rejected_candidates[0].reasons == [
        "missing_delivery_window", "missing_expiry_date"
    ]
    result = solve(rows, delivery_windows=[window])
    assert result.diagnostics.rejected_candidates[0].reasons == [
        "delivery_after_latest_arrival", "expires_by_arrival"
    ]
    window["transit_days"] = 1
    assert solve(rows, product_rules=rule, delivery_windows=[window]).allocations[0].expected_arrival_date == (
        TODAY + timedelta(days=1)
    )


@pytest.mark.parametrize("solver", SOLVERS)
def test_solver_results_are_repeatable_for_same_input(solver):
    rows = [shop(1, supply=4), shop(2, supply=4), shop(3, shortage=4), shop(4, shortage=4)]
    assert solve(rows, solver).allocations == solve(list(reversed(rows)), solver).allocations


def test_timeout_reports_unknown_without_fallback():
    data = request_data("cp_sat")
    data["solver"]["cp_sat_time_limit_seconds"] = 1e-12
    result = allocation.allocate_inventory(
        {"recommendations": [shop(1, supply=4), shop(2, shortage=4)]},
        AllocationRequest.model_validate(data),
        today=TODAY,
    )
    assert result.status == "UNKNOWN"
    assert result.diagnostics.primary_status == "UNKNOWN"
    assert not result.allocations


def test_secondary_timeout_preserves_primary_incumbent_without_optimal_claim(monkeypatch):
    clock = iter([0, 0, 6])
    monkeypatch.setattr(allocation_solvers, "perf_counter", lambda: next(clock))
    result = solve([shop(1, supply=4), shop(2, shortage=4)])
    assert result.status == "FEASIBLE"
    assert result.diagnostics.primary_status == "OPTIMAL"
    assert result.diagnostics.secondary_status == "UNKNOWN"
    assert result.allocations[0].quantity == 4


@pytest.mark.parametrize("status", ("FEASIBLE", "INFEASIBLE", "MODEL_INVALID", "UNKNOWN"))
def test_status_is_propagated_without_claiming_optimality(monkeypatch, status):
    monkeypatch.setattr(
        allocation, "solve_cp_sat",
        lambda *_: SolverOutcome(status, {0: 1} if status == "FEASIBLE" else {}),
    )
    result = solve([shop(1, supply=4), shop(2, shortage=4)])
    assert result.status == status
    assert bool(result.allocations) == (status == "FEASIBLE")


def test_solver_exception_is_reported_without_fallback(monkeypatch):
    def broken(*_):
        raise RuntimeError("Backend unavailable")
    monkeypatch.setattr(allocation, "solve_cp_sat", broken)
    result = solve([shop(1, supply=4), shop(2, shortage=4)])
    assert result.status == "ERROR"
    assert result.diagnostics.messages == ["solver_exception:RuntimeError"]
    assert not result.allocations


@pytest.mark.parametrize(("rows", "reason"), [
    ([shop(1, supply=4), shop(2, shortage=4), shop(3, shortage=4)], "donor_overallocated"),
    ([shop(1, supply=4), shop(2, supply=4), shop(3, shortage=4)], "recipient_overallocated"),
])
def test_independent_validation_refuses_faulty_solver_plan(monkeypatch, rows, reason):
    monkeypatch.setattr(allocation, "solve_cp_sat", lambda *_: SolverOutcome("OPTIMAL", {0: 4, 1: 4}))
    result = solve(rows)
    assert result.status == "ERROR"
    assert result.diagnostics.messages == [f"solution_validation_failed:{reason}"]
    assert not result.allocations
