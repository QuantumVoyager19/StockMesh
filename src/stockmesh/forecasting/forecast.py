from datetime import date, timedelta
import math
from statistics import mean, stdev

import numpy as np
import pandas as pd

from stockmesh.forecasting.features import FEATURE_COLUMNS


SUPPORTED_HORIZONS = (1, 7, 14, 30)


def features_from_history(
    demand_history,
    unmet_history,
    forecast_date: date,
    *,
    shop_id: int,
    canonical_product_id: int,
    shop_size_factor: float = 1.0,
    category_code: int = 0,
    is_local_event: bool = False,
) -> list[float]:
    if not demand_history:
        raise ValueError("At least one observed demand value is required")
    values = [float(value) for value in demand_history]
    unmet = [float(value) for value in unmet_history]
    last_7 = values[-7:]
    last_14 = values[-14:]
    lag_7 = values[-7] if len(values) >= 7 else mean(last_7)
    lag_14 = values[-14] if len(values) >= 14 else mean(last_14)
    rolling_std = stdev(last_14) if len(last_14) > 1 else 0.0
    recent_unmet = unmet[-7:]
    recent_stockouts = unmet[-14:]
    features = {
        "lag_1": values[-1],
        "lag_7": lag_7,
        "lag_14": lag_14,
        "rolling_mean_7": mean(last_7),
        "rolling_mean_14": mean(last_14),
        "rolling_std_14": rolling_std,
        "unmet_rolling_mean_7": mean(recent_unmet) if recent_unmet else 0.0,
        "stockout_rate_14": (
            sum(value > 0 for value in recent_stockouts) / len(recent_stockouts)
            if recent_stockouts
            else 0.0
        ),
        "day_of_week": forecast_date.weekday(),
        "is_weekend": int(forecast_date.weekday() >= 5),
        "month": forecast_date.month,
        "is_local_event": int(is_local_event),
        "shop_id": shop_id,
        "canonical_product_id": canonical_product_id,
        "shop_size_factor": shop_size_factor,
        "category_code": category_code,
    }
    return [float(features[column]) for column in FEATURE_COLUMNS]


def _fallback_value(history, merchant_estimate, neighborhood_estimate):
    if merchant_estimate is not None:
        if not math.isfinite(float(merchant_estimate)) or merchant_estimate < 0:
            raise ValueError("Merchant estimate must be finite and nonnegative")
        return float(merchant_estimate), "merchant_estimate"
    if neighborhood_estimate is not None:
        if not math.isfinite(float(neighborhood_estimate)) or neighborhood_estimate < 0:
            raise ValueError("Neighborhood estimate must be finite and nonnegative")
        return float(neighborhood_estimate), "neighborhood_average"
    if history:
        return float(mean(history[-7:])), "moving_average"
    return 0.0, "no_history"


def forecast_demand(
    history: pd.DataFrame,
    horizon_days: int,
    *,
    model=None,
    model_name: str = "moving_average",
    shop_id: int = 0,
    canonical_product_id: int = 0,
    shop_size_factor: float = 1.0,
    category_code: int = 0,
    merchant_estimate: float | None = None,
    neighborhood_estimate: float | None = None,
    event_dates=(),
) -> dict:
    """Forecast recursively; predicted values, never future actuals, feed later steps."""
    if horizon_days not in SUPPORTED_HORIZONS:
        raise ValueError(f"Horizon must be one of {SUPPORTED_HORIZONS}")
    required = {"sale_date", "demand_target"}
    if not required.issubset(history.columns):
        raise ValueError("History must contain sale_date and demand_target")

    ordered = history.sort_values("sale_date").copy()
    ordered["sale_date"] = pd.to_datetime(ordered["sale_date"]).dt.date
    demand_history = pd.to_numeric(
        ordered["demand_target"], errors="coerce"
    ).tolist()
    if any(pd.isna(value) or not math.isfinite(float(value)) or value < 0 for value in demand_history):
        raise ValueError("History contains invalid demand values")
    if "recorded_unmet" in ordered:
        unmet_history = pd.to_numeric(
            ordered["recorded_unmet"], errors="coerce"
        ).fillna(0).tolist()
    else:
        unmet_history = [0.0] * len(demand_history)

    if len(ordered):
        last_day = ordered["sale_date"].iloc[-1]
        history_is_sparse = any(
            (later - earlier).days != 1
            for earlier, later in zip(
                ordered["sale_date"], ordered["sale_date"].iloc[1:]
            )
        )
    else:
        last_day = date.today() - timedelta(days=1)
        history_is_sparse = False

    fallback = model is None or len(demand_history) < 14 or history_is_sparse
    if fallback:
        value, method = _fallback_value(
            demand_history, merchant_estimate, neighborhood_estimate
        )
        if history_is_sparse and method == "moving_average":
            method = "moving_average_sparse_history"
        values = [value] * horizon_days
        confidence = (
            "low"
            if history_is_sparse or len(demand_history) < 30
            else "medium"
        )
    else:
        method = model_name
        values = []
        confidence = "medium" if len(demand_history) < 30 else "high"
        known_events = set(event_dates)
        for day_offset in range(1, horizon_days + 1):
            forecast_date = last_day + timedelta(days=day_offset)
            row = features_from_history(
                demand_history,
                unmet_history,
                forecast_date,
                shop_id=shop_id,
                canonical_product_id=canonical_product_id,
                shop_size_factor=shop_size_factor,
                category_code=category_code,
                is_local_event=forecast_date in known_events,
            )
            predicted = max(
                0.0,
                float(model.predict(np.asarray([row], dtype=float))[0]),
            )
            values.append(predicted)
            demand_history.append(predicted)
            unmet_history.append(0.0)

    start_day = last_day + timedelta(days=1)
    daily = [
        {
            "forecast_date": (start_day + timedelta(days=offset)).isoformat(),
            "predicted_demand": float(value),
            "confidence": confidence,
            "method": method,
        }
        for offset, value in enumerate(values)
    ]
    return {
        "forecast_horizon_days": horizon_days,
        "predicted_demand": float(sum(values)),
        "confidence": confidence,
        "method": method,
        "daily": daily,
    }
