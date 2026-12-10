from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from stockmesh.optimization.graph import build_business_graph
from stockmesh.optimization.schemas import OptimizationPolicy, TransferQuote


TODAY = date(2026, 12, 9)


@pytest.fixture
def policy():
    return OptimizationPolicy(
        sourcing_radius_km=5,
        transfer_quotes={1001: {"unit": "pack", "price_per_unit_inr": "28.00"}},
        transport_base_inr="4",
        transport_per_km_inr="2",
        platform_fee_rate="0.02",
        minimum_supplier_margin="0.05",
        minimum_receiver_margin="0.10",
    )


@pytest.fixture
def network():
    supplier = {
        "shop_id": 1,
        "shop_product_id": 11,
        "canonical_product_id": 1001,
        "unit": "packs",
        "latitude": 0,
        "longitude": 179.99,
        "current_stock": 45,
        "reserved_stock": 5,
        "available_stock": 40,
        "transferable_surplus": 30,
        "shortage": 0,
        "procurement_cost": 25,
        "selling_price": 35,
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
    receiver = {
        **supplier,
        "shop_id": 2,
        "shop_product_id": 22,
        "unit": "pack",
        "longitude": -179.99,
        "transferable_surplus": 0,
        "shortage": 20.9,
    }
    return {"recommendations": [supplier, receiver]}


def test_directed_graph_weights_and_economics(network, policy):
    graph, result = build_business_graph(network, policy, today=TODAY)
    assert graph.is_directed()
    assert list(graph.edges) == [(11, 22)]
    candidate, = result.candidates
    assert candidate.quantity == Decimal("20")
    assert candidate.distance_km == pytest.approx(2.2239, rel=1e-4)
    assert candidate.status == "pending_both_approvals"
    assert not candidate.demo_only
    assert candidate.economics.transport_cost_inr == Decimal("8.45")
    assert candidate.economics.platform_fee_inr == Decimal("11.20")
    assert candidate.economics.supplier_profit_inr == Decimal("60")
    assert candidate.economics.receiver_profit_inr == Decimal("120.35")
    assert candidate.economics.supplier_margin == Decimal(60) / 560
    assert candidate.economics.receiver_margin == Decimal("120.35") / 700
    assert graph.edges[11, 22]["weight"] == Decimal("579.65") / 20
    assert graph.edges[11, 22]["capacity"] == candidate.quantity


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"sourcing_radius_km": 1}, "outside_sourcing_radius"),
        ({"transfer_quotes": {}}, "missing_transfer_price"),
        (
            {"transfer_quotes": {1001: TransferQuote(unit="kg", price_per_unit_inr="28.00")}},
            "transfer_quote_unit_mismatch",
        ),
        ({"minimum_supplier_margin": Decimal("0.20")}, "supplier_margin_below_minimum"),
        ({"minimum_receiver_margin": Decimal("0.20")}, "receiver_margin_below_minimum"),
        ({"transport_base_inr": Decimal("200")}, "receiver_margin_below_minimum"),
    ],
)
def test_rejects_infeasible_pairs(network, policy, change, reason):
    graph, result = build_business_graph(network, policy.model_copy(update=change), today=TODAY)
    assert not graph.edges
    assert reason in result.rejected_pairs[0].reasons


@pytest.mark.parametrize(
    ("side", "change", "reason"),
    [
        (0, {"latitude": 91}, "latitude:less_than_equal"),
        (1, {"longitude": float("nan")}, "longitude:finite_number"),
        (0, {"transferable_surplus": 41}, "unsafe_stock_quantities"),
        (1, {"as_of_date": (TODAY - timedelta(days=3)).isoformat()}, "forecast_not_fresh"),
        (1, {"transfer_allowed": False}, "transfer_blocked"),
        (0, {"data_provenance": "synthetic"}, "demo_provenance_disabled"),
    ],
)
def test_rejects_invalid_rows(network, policy, side, change, reason):
    network["recommendations"][side].update(change)
    graph, result = build_business_graph(network, policy, today=TODAY)
    assert not graph.edges
    assert reason in result.rejected_rows[0].reasons


def test_reports_missing_fields_and_duplicate_identities(network, policy):
    supplier, receiver = network["recommendations"]
    del receiver["selling_price"]
    network["recommendations"].append({**supplier, "shop_product_id": 12})
    _, result = build_business_graph(network, policy, today=TODAY)
    assert [item.reasons for item in result.rejected_rows] == [
        ["duplicate_shop_canonical_product"],
        ["selling_price:missing"],
        ["duplicate_shop_canonical_product"],
    ]


def test_distinct_canonical_ids_and_unsafe_pairs_are_not_matched(network, policy):
    receiver = network["recommendations"][1]
    receiver["unit"] = "bottle"
    graph, result = build_business_graph(network, policy, today=TODAY)
    assert not graph.edges
    assert result.rejected_pairs[0].reasons == ["incompatible_units"]
    receiver["canonical_product_id"] = 1002
    graph, result = build_business_graph(network, policy, today=TODAY)
    assert not graph.edges
    assert result.rejected_pairs == []


def test_fractional_quantity_with_sub_paisa_revenue_is_rejected(network, policy):
    supplier, receiver = network["recommendations"]
    supplier["unit"] = receiver["unit"] = "kg"
    policy.transfer_quotes[1001] = TransferQuote(unit="kg", price_per_unit_inr="28.00")
    receiver["shortage"] = "0.001"
    receiver["selling_price"] = "0.01"
    _, result = build_business_graph(network, policy, today=TODAY)
    assert result.rejected_pairs[0].reasons == ["value_below_currency_increment"]


def test_policy_requires_explicit_costs_and_valid_rates(policy):
    fields = policy.model_dump(exclude={"transport_base_inr"})
    with pytest.raises(ValidationError, match="transport_base_inr"):
        OptimizationPolicy.model_validate(fields)
    with pytest.raises(ValidationError, match="platform_fee_rate"):
        OptimizationPolicy.model_validate({**policy.model_dump(), "platform_fee_rate": 1.1})
