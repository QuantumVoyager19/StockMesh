from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from stockmesh.optimization import procurement
from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.procurement_costs import apportion, merchandise_cost
from stockmesh.optimization.procurement_schemas import ProcurementRequest, SupplierQuote
from stockmesh.optimization.procurement_solver import Outcome

from test_allocation import TODAY, request_data, shop


def quote(product=1001, *, unit="pack", **changes):
    return {
        "quote_id": str(product), "canonical_product_id": product, "unit": unit,
        "valid_from": TODAY, "valid_until": TODAY + timedelta(days=7),
        "unit_price_paise": 1000, "available_quantity": "30", "pack_size": "1",
        "variable_delivery_paise_per_unit": 0, "lead_days": 1, **changes,
    }


def supplier(key="wholesale", *, catalogue=None, coverage=(1, 2, 3, 4), **changes):
    return {
        "supplier_id": key, "provenance": "supplied", "covered_shop_ids": list(coverage),
        "fixed_delivery_paise": 0, "platform_fee_paise": 0,
        "catalogue": catalogue if catalogue is not None else [quote()], **changes,
    }


def procurement_request(rows, suppliers, *, transfer=False, **changes):
    alloc = request_data("cp_sat", variable=0)
    if not transfer:
        alloc["policy"]["transfer_quotes"] = {}
    return {
        "allocation": alloc, "suppliers": suppliers,
        "budgets": [{"shop_id": key, "budget_paise": 200000}
                    for key in sorted({row["shop_id"] for row in rows})],
        "requirements": [
            {"shop_product_id": row["shop_product_id"], "deadline": TODAY + timedelta(days=4),
             "expected_sell_through": "0.9"} for row in rows if row["shortage"]
        ],
        **changes,
    }


def solve(rows, suppliers, **options):
    request = ProcurementRequest.model_validate(procurement_request(rows, suppliers, **options))
    network = {"recommendations": rows}
    allocation = allocate_inventory(network, request.allocation, today=TODAY)
    result = procurement.plan_procurement(network, allocation, request, today=TODAY)
    return result


def test_individual_purchase_and_retail_economics():
    result = solve(
        [shop(1, shortage=3)],
        [supplier(fixed_delivery_paise=51, platform_fee_paise=9,
                  catalogue=[quote(variable_delivery_paise_per_unit=10)])],
    )
    assert result.status == "OPTIMAL"
    assert result.landed_paise == 3090
    assert result.total_individual_paise == 3090
    item, = result.shops
    assert item.expected_retail_revenue_paise == 10800
    assert item.expected_profit_paise == 7710
    assert item.savings_paise == 0


@pytest.mark.parametrize(("mode", "merchandise", "total"), [
    ("all_unit", 6400, 6588), ("incremental", 7400, 7588),
])
def test_bulk_discounts_and_exact_shared_charges(mode, merchandise, total):
    rows = [shop(1, shortage=4), shop(2, shortage=4)]
    request = supplier(
        fixed_delivery_paise=101, platform_fee_paise=7,
        catalogue=[quote(variable_delivery_paise_per_unit=10, discount_mode=mode,
                         tiers=[{"threshold": 5, "unit_price_paise": 800}])],
    )
    result = solve(rows, [request], shared_cost_basis="quantity")
    assert result.status == "OPTIMAL"
    assert result.landed_paise == total
    assert result.cost.product_paise == merchandise
    assert result.cost.shared_delivery_paise == 101
    assert result.cost.variable_delivery_paise == 80
    assert result.cost.platform_fee_paise == 7
    assert result.total_individual_paise == 8296
    assert result.total_savings_paise == 8296 - total
    assert [shop.cost.shared_delivery_paise for shop in result.shops] == [50, 51]
    assert sum(shop.landed_paise for shop in result.shops) == total


def test_multiple_tiers_and_cumulative_rounding():
    raw = quote(tiers=[
        {"threshold": 5, "unit_price_paise": 800}, {"threshold": 8, "unit_price_paise": 600},
    ])
    assert merchandise_cost(SupplierQuote.model_validate(raw), 9000)[0] == 5400
    assert merchandise_cost(
        SupplierQuote.model_validate({**raw, "discount_mode": "incremental"}), 9000
    )[0] == 8000
    assert apportion(101, {3: 3, 1: 1, 2: 2}) == {1: 16, 2: 34, 3: 51}


def test_weight_and_purchase_value_allocations_with_multiple_products():
    rows = [shop(1, shortage=2), shop(2, shortage=2, product=1002)]
    profile = supplier(fixed_delivery_paise=100, catalogue=[
        quote(weight_grams_per_unit=1000), quote(1002, unit_price_paise=3000, weight_grams_per_unit=2000),
    ])
    for basis, expected in (("weight", [33, 67]), ("purchase_value", [25, 75])):
        result = solve(rows, [profile], shared_cost_basis=basis)
        order, = result.orders
        assert len(order.products) == 2
        assert [item.cost.shared_delivery_paise for item in result.shops] == expected


def test_supplier_product_moq_capacity_and_split_orders():
    rows = [shop(1, shortage=7)]
    profiles = [
        supplier("cheap", minimum_order_quantity=4, minimum_order_unit="packs",
                 catalogue=[quote(available_quantity=4, minimum_quantity=4, maximum_quantity=4)]),
        supplier("second", minimum_order_value_paise=3000,
                 catalogue=[quote(unit_price_paise=1200, available_quantity=3)]),
    ]
    result = solve(rows, profiles)
    assert [order.products[0].quantity for order in result.orders] == [4, 3]
    assert result.landed_paise == 7600
    assert result.shortages[0].unfulfilled_quantity == 0
    partial = solve(rows, profiles[:1])
    assert partial.shortages[0].unfulfilled_quantity == 3


def test_does_not_overbuy_for_moq_without_paid_risk_allowance():
    rows = [shop(1, shortage=4)]
    profile = supplier(catalogue=[quote(minimum_quantity=5)])
    assert solve(rows, [profile]).shortages[0].procurement_quantity == 0
    result = solve(rows, [profile], requirements=[{
        "shop_product_id": 1, "deadline": TODAY + timedelta(days=4), "expected_sell_through": 1,
        "overstock": {"maximum_quantity": 1, "holding_risk_paise_per_unit": 25},
    }])
    assert result.shortages[0].overstock_quantity == 1
    assert result.shops[0].expected_retail_revenue_paise == 16000
    assert result.shops[0].holding_risk_paise == 25


@pytest.mark.parametrize(("changes", "reason"), [
    ({"valid_from": TODAY - timedelta(days=4), "valid_until": TODAY - timedelta(days=1)}, "quote_outside_validity_window"),
    ({"lead_days": 5}, "delivery_after_deadline"),
    ({"expiry_date": TODAY + timedelta(days=1)}, "insufficient_shelf_life"),
    ({"unit": "bottle"}, "incompatible_quote_unit"),
])
def test_supplier_quote_eligibility(changes, reason):
    result = solve([shop(1, shortage=3)], [supplier(catalogue=[quote(**changes)])])
    assert not result.orders
    assert any(item.reason == reason for item in result.diagnostics)


def test_missing_catalogue_budget_and_service_coverage_are_reported():
    rows = [shop(1, shortage=3)]
    assert solve(rows, []).diagnostics[0].reason == "missing_supplier_quote"
    assert solve(rows, [supplier(coverage=(2,))]).diagnostics[0].reason == "outside_supplier_service_coverage"
    assert solve(rows, [supplier()], budgets=[]).diagnostics[0].reason == "missing_shop_budget"


def test_budget_profit_floor_and_expected_sale_constraints():
    rows = [shop(1, shortage=4)]
    budget = [{"shop_id": 1, "budget_paise": 2050, "minimum_expected_profit_paise": 100}]
    result = solve(rows, [supplier()], budgets=budget)
    assert result.shortages[0].procurement_quantity == 2
    assert not solve(rows, [supplier(catalogue=[quote(unit_price_paise=5000)])]).orders
    budget[0]["minimum_expected_profit_paise"] = 6000
    assert not solve(rows, [supplier()], budgets=budget).orders


def test_fractional_pack_multiples_preserve_remaining_demand():
    result = solve(
        [shop(1, shortage="1.0214", unit="kg")],
        [supplier(catalogue=[quote(unit="kg", pack_size="0.125", order_multiple="0.25",
                                   unit_price_paise=1001)])],
    )
    row, = result.shortages
    assert row.procurement_quantity == 1
    assert row.unfulfilled_quantity == Decimal("0.0214")
    assert result.landed_paise == 1001


def test_default_protects_each_shop_even_when_collective_total_is_cheaper():
    rows = [shop(1, shortage=2), shop(2, shortage=2)]
    common = supplier(catalogue=[quote(tiers=[{"threshold": 4, "unit_price_paise": 600}])])
    local = supplier("local", coverage=(1,), catalogue=[quote(unit_price_paise=500)])
    safe = solve(rows, [common, local])
    override = solve(rows, [common, local], allow_worse_off=True)
    assert safe.landed_paise == 3000
    assert safe.total_savings_paise == 0
    assert override.landed_paise == 2400
    assert override.shops[0].savings_paise == -200
    assert override.total_savings_paise == 600


def test_unavailable_individual_alternative_keeps_savings_unknown():
    result = solve(
        [shop(1, shortage=2), shop(2, shortage=2)],
        [supplier(catalogue=[quote(minimum_quantity=4)])],
    )
    assert result.landed_paise == 4000
    assert result.total_savings_paise is None
    assert all(shop.individual_status == "INFEASIBLE" for shop in result.shops)


def test_phase_2_proposals_are_deducted_once_and_direct_wholesale_can_cost_less():
    rows = [shop(1, supply=2), shop(2, shortage=5)]
    rows[1]["confirmed_incoming_stock"] = 1
    params = procurement_request(rows, [supplier()], transfer=True, compare_direct_wholesale=True)
    params["requirements"][0]["expected_sell_through"] = "0.95"
    params["allocation"]["delivery_windows"] = [{
        "supplying_shop_product_id": 1, "receiving_shop_product_id": 2, "transit_days": 1,
    }]
    request = ProcurementRequest.model_validate(params)
    network = {"recommendations": rows}
    allocation = allocate_inventory(network, request.allocation, today=TODAY)
    result = procurement.plan_procurement(network, allocation, request, today=TODAY)
    assert result.conditional_on_proposed_transfers
    balance, = result.shortages
    assert balance.proposed_transfer_quantity == 2
    assert balance.confirmed_incoming_quantity == 1
    assert balance.procurement_quantity == 3
    assert result.direct_comparison.direct_wholesale_paise == 5000
    assert result.direct_comparison.savings_vs_direct_paise < 0


def test_duplicate_inputs_and_solver_failures(monkeypatch):
    rows = [shop(1, shortage=3)]
    with pytest.raises(ValidationError, match="duplicate supplier_id"):
        ProcurementRequest.model_validate(procurement_request(rows, [supplier(), supplier()]))

    monkeypatch.setattr(procurement.ProcurementModel, "solve", lambda *_: Outcome("MODEL_INVALID", "MODEL_INVALID"))
    result = solve(rows, [supplier()])
    assert result.status == "MODEL_INVALID"
    assert not result.orders


def test_timeout_returns_no_unverified_plan():
    result = solve([shop(1, shortage=3)], [supplier()], time_limit_seconds=1e-10)
    assert result.status == "UNKNOWN"
    assert not result.orders


def test_individual_mode_still_shares_supplier_stock():
    result = solve(
        [shop(1, shortage=4), shop(2, shortage=4)],
        [supplier(catalogue=[quote(available_quantity=5)])],
        mode="individual",
    )
    assert result.status == "OPTIMAL"
    assert sum(row.procurement_quantity for row in result.shortages) == 5
    assert sum(row.unfulfilled_quantity for row in result.shortages) == 3


def test_reliability_and_required_shelf_life_are_based_on_supplied_data():
    rows = [shop(1, shortage=3)]
    missing_reliability = solve(rows, [supplier()], minimum_reliability="0.8")
    assert missing_reliability.diagnostics[0].reason == "missing_supplier_reliability"
    result = solve(rows, [supplier(reliability_score="0.9")], minimum_reliability="0.8")
    assert result.orders[0].reliability_score == Decimal("0.9")
    result = solve(rows, [supplier()], requirements=[{
        "shop_product_id": 1, "deadline": TODAY + timedelta(days=4), "expected_sell_through": 1,
        "minimum_shelf_life_days": 2,
    }])
    assert result.diagnostics[0].reason == "missing_required_expiry_date"


def test_independent_validation_blocks_duplicate_procurement(monkeypatch):
    def invalid_model(*_):
        return Outcome("OPTIMAL", "OPTIMAL", "OPTIMAL", {("first", 1): 3000, ("second", 1): 3000})

    monkeypatch.setattr(procurement.ProcurementModel, "solve", invalid_model)
    result = solve([shop(1, shortage=3)], [supplier("first"), supplier("second")])
    assert result.status == "MODEL_INVALID"
    assert not result.orders
    assert result.diagnostics[-1].reason == "procurement_exceeds_shop_requirement"


def test_feasible_backend_status_is_retained(monkeypatch):
    real_solve = procurement.ProcurementModel.solve

    def solve_with_timeout(model, *args, **kwargs):
        result = real_solve(model, *args, **kwargs)
        if not kwargs.get("exact_basket"):
            result.status, result.secondary = "FEASIBLE", "UNKNOWN"
        return result

    monkeypatch.setattr(procurement.ProcurementModel, "solve", solve_with_timeout)
    result = solve([shop(1, shortage=3)], [supplier()])
    assert result.status == "FEASIBLE" and result.secondary_status == "UNKNOWN"
    assert result.shortages[0].procurement_quantity == 3
