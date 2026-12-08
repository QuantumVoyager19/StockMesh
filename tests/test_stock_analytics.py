import pytest

from stockmesh.analytics.inventory import (
    analyze_inventory_position,
    estimate_safety_stock,
)
from stockmesh.preprocessing.units import is_indivisible_unit


def test_safety_stock_uses_service_level_and_lead_time():
    result = estimate_safety_stock([4, 6, 5, 7, 3, 8, 4, 6] * 2, 4, 0.95)

    assert result["safety_stock"] > 0
    assert result["confidence"] == "medium"


def test_safety_stock_flags_insufficient_history_and_rejects_invalid_inputs():
    assert estimate_safety_stock([1, 2], 3)["confidence"] == "low"
    with pytest.raises(ValueError, match="required"):
        estimate_safety_stock([1, 2, 3], None)
    with pytest.raises(ValueError, match="nonnegative"):
        estimate_safety_stock([1, -2, 3], 2)


def test_inventory_analysis_caps_transferable_surplus_and_requires_matching_period():
    result = analyze_inventory_position(
        current_stock=12,
        reserved_stock=4,
        confirmed_incoming_stock=10,
        outstanding_backorders=0,
        predicted_demand=5,
        safety_stock=2,
        forecast_horizon_days=7,
        protection_period_days=7,
    )

    assert result["inventory_position"] == 18
    assert result["surplus"] == 11
    assert result["transferable_surplus"] == 8
    with pytest.raises(ValueError, match="exactly"):
        analyze_inventory_position(
            current_stock=1,
            reserved_stock=0,
            confirmed_incoming_stock=0,
            outstanding_backorders=0,
            predicted_demand=1,
            safety_stock=0,
            forecast_horizon_days=7,
            protection_period_days=14,
        )


def test_indivisible_transfer_quantities_are_whole_and_never_exceed_available_stock():
    result = analyze_inventory_position(
        current_stock=12,
        reserved_stock=4,
        confirmed_incoming_stock=10,
        outstanding_backorders=0,
        predicted_demand=5,
        safety_stock=2,
        forecast_horizon_days=7,
        protection_period_days=7,
        indivisible_unit=True,
    )

    assert result["surplus"] == 11
    assert result["transferable_surplus"] == 8
    assert result["transferable_surplus"] <= result["available_stock"]
    assert (
        result["inventory_position"] - result["transferable_surplus"]
        >= result["target_inventory"]
    )

    fractional_surplus = analyze_inventory_position(
        current_stock=21,
        reserved_stock=0,
        confirmed_incoming_stock=47,
        outstanding_backorders=0,
        predicted_demand=42.4588279724,
        safety_stock=4.9016424972,
        forecast_horizon_days=7,
        protection_period_days=7,
        indivisible_unit=True,
    )
    assert fractional_surplus["transferable_surplus"] == 20

    physically_capped = analyze_inventory_position(
        current_stock=5,
        reserved_stock=0,
        confirmed_incoming_stock=52,
        outstanding_backorders=0,
        predicted_demand=23.3113224506,
        safety_stock=5.0726108537,
        forecast_horizon_days=7,
        protection_period_days=7,
        indivisible_unit=True,
    )
    assert physically_capped["surplus"] > physically_capped["available_stock"]
    assert physically_capped["transferable_surplus"] == 5

    subunit_surplus = analyze_inventory_position(
        current_stock=1,
        reserved_stock=0,
        confirmed_incoming_stock=0,
        outstanding_backorders=0,
        predicted_demand=0.4,
        safety_stock=0.4,
        forecast_horizon_days=7,
        protection_period_days=7,
        indivisible_unit=True,
    )
    assert subunit_surplus["transferable_surplus"] == 0


def test_stale_forecasts_cannot_authorize_transfers():
    result = analyze_inventory_position(
        current_stock=21,
        reserved_stock=0,
        confirmed_incoming_stock=47,
        outstanding_backorders=0,
        predicted_demand=10,
        safety_stock=2,
        forecast_horizon_days=7,
        protection_period_days=7,
        indivisible_unit=True,
        transfer_allowed=False,
    )

    assert result["surplus"] > 0
    assert result["transferable_surplus"] == 0
    assert result["transfer_allowed"] is False


def test_transferable_surplus_respects_units_that_allow_fractional_quantities():
    assert is_indivisible_unit("pack") is True
    assert is_indivisible_unit("bottle") is True
    assert is_indivisible_unit("kg") is False
    assert is_indivisible_unit("ml") is False
