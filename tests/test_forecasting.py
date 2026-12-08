from datetime import date, timedelta

import pandas as pd

from stockmesh.forecasting.evaluation import evaluate_forecasters, train_and_evaluate
from stockmesh.forecasting.features import build_feature_frame
from stockmesh.forecasting.forecast import forecast_demand


def sample_sales(days=70, product_count=3):
    rows = []
    start = date(2026, 1, 1)
    for product_id in range(1, product_count + 1):
        for offset in range(days):
            rows.append(
                {
                    "shop_id": 1 + (product_id % 2),
                    "shop_product_id": product_id,
                    "canonical_product_id": product_id + 100,
                    "sale_date": (start + timedelta(days=offset)).isoformat(),
                    "quantity_sold": 2 + (offset % 4),
                    "is_local_event": offset in {20, 45},
                }
            )
    return pd.DataFrame(rows)


def test_features_use_only_prior_observations_and_recorded_unmet_demand():
    sales = sample_sales(days=20, product_count=1)
    unmet = pd.DataFrame(
        [
            {
                "shop_product_id": 1,
                "occurred_at": "2026-01-05T17:00:00+05:30",
                "unmet_quantity": 3,
            }
        ]
    )
    features = build_feature_frame(sales, unmet)
    target_day = features.loc[features["sale_date"] == pd.Timestamp("2026-01-06")].iloc[0]
    assert target_day["lag_1"] == 2 + (4 % 4) + 3

    changed = sales.copy()
    changed.loc[changed["sale_date"] == "2026-01-20", "quantity_sold"] = 1000
    before_change = build_feature_frame(changed, unmet)
    earlier = before_change.loc[
        before_change["sale_date"] == pd.Timestamp("2026-01-19")
    ].iloc[0]
    original = features.loc[features["sale_date"] == pd.Timestamp("2026-01-19")].iloc[0]
    assert earlier["lag_1"] == original["lag_1"]

    sales_without_event_day = sales.loc[sales["sale_date"] != "2026-01-05"]
    event_only_day = build_feature_frame(sales_without_event_day, unmet)
    event_target = event_only_day.loc[
        event_only_day["sale_date"] == pd.Timestamp("2026-01-05")
    ].iloc[0]
    assert event_target["target"] == 3
    assert event_target["lag_1"] == 2 + (3 % 4)


def test_recursive_forecast_uses_its_own_predictions():
    class IncrementModel:
        def predict(self, features):
            return features[:, 0] + 1

    history = pd.DataFrame(
        {
            "sale_date": pd.date_range("2026-01-01", periods=20),
            "demand_target": [1.0] * 20,
            "recorded_unmet": [0.0] * 20,
        }
    )
    result = forecast_demand(
        history,
        7,
        model=IncrementModel(),
        model_name="test_model",
        shop_id=1,
        canonical_product_id=101,
    )

    assert [row["predicted_demand"] for row in result["daily"]] == list(
        map(float, range(2, 9))
    )
    assert result["predicted_demand"] == 35


def test_chronological_evaluation_reports_baseline_and_both_estimators():
    sales = sample_sales()
    report = evaluate_forecasters(sales, horizons=(1, 7))

    assert report["cutoff_date"] > "2026-01-01"
    assert report["selected_method"] in {"moving_average", "random_forest", "xgboost"}
    assert report["validation_cutoff_date"] < report["cutoff_date"]
    assert report["selection_horizon_days"] == 7
    selection_scores = report["validation_metrics"][
        str(report["selection_horizon_days"])
    ]
    assert report["selected_method"] == min(
        selection_scores, key=lambda method: selection_scores[method]["mae"]
    )
    assert set(report["metrics"]["7"]) == {
        "moving_average",
        "random_forest",
        "xgboost",
    }
    assert report["metrics"]["7"]["random_forest"]["count"] == 21
    assert "wape" in report["metrics"]["7"]["xgboost"]


def test_saved_model_metadata_tracks_training_dates_and_provenance(tmp_path):
    sales = sample_sales(days=70, product_count=1)
    sales["is_synthetic"] = True

    train_and_evaluate(
        sales,
        horizons=(1, 7),
        output_dir=tmp_path,
    )

    import json

    metadata = json.loads((tmp_path / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["training_data"]["first_date"] == "2026-01-01"
    assert metadata["training_data"]["last_date"] == "2026-03-11"
    assert metadata["training_data"]["sales_rows"] == 70
    assert metadata["training_data"]["provenance"] == "synthetic"
    assert metadata["training_data_is_synthetic"] is True
