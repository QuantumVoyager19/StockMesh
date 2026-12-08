import math
from statistics import NormalDist

import numpy as np


def estimate_safety_stock(
    daily_demand,
    lead_time_days: int | None,
    service_level: float = 0.95,
    minimum_history_days: int = 14,
) -> dict:
    """Estimate safety stock for independent daily demand and fixed lead time."""
    if lead_time_days is None:
        raise ValueError("Supplier lead time is required")
    if not isinstance(lead_time_days, int) or lead_time_days < 0:
        raise ValueError("Lead time must be a nonnegative integer")
    if not 0 < service_level < 1:
        raise ValueError("Service level must be between 0 and 1")
    if minimum_history_days < 2:
        raise ValueError("Minimum history must be at least two days")

    values = np.asarray(list(daily_demand), dtype=float)
    if not np.isfinite(values).all() or (values < 0).any():
        raise ValueError("Demand history must contain finite, nonnegative values")
    if values.size < minimum_history_days:
        return {
            "safety_stock": 0.0,
            "confidence": "low",
            "history_days": int(values.size),
            "reason": "Insufficient demand history; safety stock is not estimated",
        }
    if lead_time_days == 0:
        return {
            "safety_stock": 0.0,
            "confidence": "high",
            "history_days": int(values.size),
            "reason": "Zero lead time",
        }

    z_score = NormalDist().inv_cdf(service_level)
    demand_std = float(np.std(values, ddof=1))
    stock = z_score * demand_std * math.sqrt(lead_time_days)
    return {
        "safety_stock": max(0.0, stock),
        "confidence": "medium" if values.size < 30 else "high",
        "history_days": int(values.size),
        "reason": "Independent daily demand with fixed lead time",
    }


def analyze_inventory_position(
    *,
    current_stock: float,
    reserved_stock: float,
    confirmed_incoming_stock: float,
    outstanding_backorders: float,
    predicted_demand: float,
    safety_stock: float,
    forecast_horizon_days: int,
    protection_period_days: int,
    indivisible_unit: bool = False,
    transfer_allowed: bool = True,
) -> dict:
    """Calculate stock needs while limiting transfers to unreserved stock."""
    quantities = {
        "current_stock": current_stock,
        "reserved_stock": reserved_stock,
        "confirmed_incoming_stock": confirmed_incoming_stock,
        "outstanding_backorders": outstanding_backorders,
        "predicted_demand": predicted_demand,
        "safety_stock": safety_stock,
    }
    for name, value in quantities.items():
        if not math.isfinite(float(value)) or float(value) < 0:
            raise ValueError(f"{name} must be finite and nonnegative")
    if reserved_stock > current_stock:
        raise ValueError("Reserved stock cannot exceed current stock")
    if forecast_horizon_days <= 0 or protection_period_days <= 0:
        raise ValueError("Forecast and protection periods must be positive")
    if protection_period_days != forecast_horizon_days:
        raise ValueError(
            "Predicted demand must cover exactly the configured protection period"
        )

    available = current_stock - reserved_stock
    position = available + confirmed_incoming_stock - outstanding_backorders
    target = predicted_demand + safety_stock
    surplus = max(0.0, position - target)
    shortage = max(0.0, target - position)
    transferable = min(surplus, available) if transfer_allowed else 0.0
    if indivisible_unit:
        transferable = float(math.floor(transferable))
    return {
        "current_stock": float(current_stock),
        "reserved_stock": float(reserved_stock),
        "available_stock": float(available),
        "confirmed_incoming_stock": float(confirmed_incoming_stock),
        "outstanding_backorders": float(outstanding_backorders),
        "inventory_position": float(position),
        "predicted_demand": float(predicted_demand),
        "safety_stock": float(safety_stock),
        "target_inventory": float(target),
        "surplus": float(surplus),
        "shortage": float(shortage),
        "transferable_surplus": float(transferable),
        "forecast_horizon_days": forecast_horizon_days,
        "protection_period_days": protection_period_days,
        "transfer_allowed": transfer_allowed,
        "stockout_risk": position <= safety_stock,
    }
