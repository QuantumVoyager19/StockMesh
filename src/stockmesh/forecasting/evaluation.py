from pathlib import Path
import json

import matplotlib
matplotlib.use("Agg")

import numpy as np
import pandas as pd
from matplotlib import pyplot as plt

from stockmesh.forecasting.features import FEATURE_COLUMNS, build_feature_frame
from stockmesh.forecasting.forecast import (
    SUPPORTED_HORIZONS,
    features_from_history,
)
from stockmesh.forecasting.models import build_estimators


def _daily_targets(sales: pd.DataFrame, unmet: pd.DataFrame | None) -> pd.DataFrame:
    daily = sales.copy()
    daily["sale_date"] = pd.to_datetime(daily["sale_date"], errors="coerce").dt.normalize()
    daily["quantity_sold"] = pd.to_numeric(daily["quantity_sold"], errors="coerce")
    if "canonical_product_id" not in daily:
        daily["canonical_product_id"] = daily["shop_product_id"]
    if "is_local_event" not in daily:
        daily["is_local_event"] = False
    daily["recorded_unmet"] = 0.0
    if unmet is not None and not unmet.empty:
        events = unmet.copy()
        events["sale_date"] = pd.to_datetime(
            events["occurred_at"].astype(str).str.slice(0, 10), errors="coerce"
        ).dt.normalize()
        events["unmet_quantity"] = pd.to_numeric(
            events["unmet_quantity"], errors="coerce"
        )
        totals = events.groupby(
            ["shop_product_id", "sale_date"], as_index=False
        )["unmet_quantity"].sum()
        if {"shop_product_id", "shop_id", "canonical_product_id"}.issubset(events.columns):
            product_metadata = events.groupby("shop_product_id", as_index=False).agg(
                shop_id=("shop_id", "first"),
                canonical_product_id=("canonical_product_id", "first"),
            )
            totals = totals.merge(
                product_metadata, on="shop_product_id", how="left", validate="many_to_one"
            )
        daily = daily.merge(
            totals,
            on=["shop_product_id", "sale_date"],
            how="outer",
            validate="one_to_one",
            suffixes=("", "_unmet"),
        )
        for column in ("shop_id", "canonical_product_id"):
            unmet_column = f"{column}_unmet"
            if unmet_column in daily:
                daily[column] = daily[column].fillna(daily[unmet_column])
                daily = daily.drop(columns=[unmet_column])
        daily["quantity_sold"] = daily["quantity_sold"].fillna(0)
        daily["is_local_event"] = daily["is_local_event"].fillna(False)
        daily["recorded_unmet"] = daily["unmet_quantity"].fillna(0)
        daily = daily.drop(columns=["unmet_quantity"])
    daily["demand_target"] = daily["quantity_sold"] + daily["recorded_unmet"]
    return daily.sort_values(["shop_product_id", "sale_date"])


def _metrics(records: list[dict]) -> dict:
    if not records:
        return {"count": 0, "mae": None, "rmse": None, "wape": None, "bias": None}
    actual = np.asarray([row["actual"] for row in records], dtype=float)
    predicted = np.asarray([row["predicted"] for row in records], dtype=float)
    errors = predicted - actual
    total_actual = float(np.abs(actual).sum())
    spike_records = [row for row in records if row["is_demand_spike"]]
    return {
        "count": int(len(actual)),
        "mae": float(np.abs(errors).mean()),
        "rmse": float(np.sqrt(np.square(errors).mean())),
        "wape": float(np.abs(errors).sum() / total_actual) if total_actual else None,
        "bias": float(errors.sum() / total_actual) if total_actual else None,
        "spike_mae": (
            float(np.mean([abs(row["predicted"] - row["actual"]) for row in spike_records]))
            if spike_records
            else None
        ),
    }


def _records_by_group(records: list[dict], field: str):
    grouped = {}
    for row in records:
        grouped.setdefault(row[field], []).append(row)
    return {str(key): _metrics(rows) for key, rows in grouped.items()}


def _write_charts(report: dict, output_path: Path, selected_estimator=None):
    horizons = sorted(int(value) for value in report["metrics"])
    methods = list(report["metrics"][str(horizons[0])])
    figure, axis = plt.subplots(figsize=(8, 5))
    for method in methods:
        errors = [
            report["metrics"][str(horizon)][method]["mae"]
            for horizon in horizons
        ]
        axis.plot(horizons, errors, marker="o", label=method.replace("_", " "))
    axis.set(title="Chronological holdout MAE by forecast horizon", xlabel="Days", ylabel="MAE")
    axis.legend()
    figure.tight_layout()
    figure.savefig(output_path / "model_comparison.png", dpi=140)
    plt.close(figure)

    largest_horizon = max(horizons)
    selected_method = report["selected_method"]
    records = report["predictions"][str(largest_horizon)][selected_method]
    if records:
        by_product = {}
        for row in records:
            by_product[row["canonical_product_id"]] = (
                by_product.get(row["canonical_product_id"], 0) + row["actual"]
            )
        selected_product = max(by_product, key=by_product.get)
        product_rows = sorted(
            (
                row for row in records
                if row["canonical_product_id"] == selected_product
            ),
            key=lambda row: row["forecast_date"],
        )
        figure, axis = plt.subplots(figsize=(10, 5))
        axis.plot(
            [row["forecast_date"] for row in product_rows],
            [row["actual"] for row in product_rows],
            marker="o",
            label="Observed demand",
        )
        axis.plot(
            [row["forecast_date"] for row in product_rows],
            [row["predicted"] for row in product_rows],
            marker="o",
            label="Forecast",
        )
        axis.set(
            title=f"Holdout actual vs forecast (product {selected_product})",
            xlabel="Date",
            ylabel="Daily quantity",
        )
        axis.tick_params(axis="x", rotation=45)
        axis.legend()
        figure.tight_layout()
        figure.savefig(output_path / "actual_vs_predicted.png", dpi=140)
        plt.close(figure)

    group_rows = []
    for horizon, methods_report in report["per_shop"].items():
        for method, shops_report in methods_report.items():
            for shop_id, metrics in shops_report.items():
                group_rows.append(
                    {"level": "shop", "group_id": shop_id, "horizon_days": horizon,
                     "method": method, **metrics}
                )
    for horizon, methods_report in report["per_product"].items():
        for method, products_report in methods_report.items():
            for product_id, metrics in products_report.items():
                group_rows.append(
                    {"level": "product", "group_id": product_id, "horizon_days": horizon,
                     "method": method, **metrics}
                )
    pd.DataFrame(group_rows).to_csv(
        output_path / "per_group_metrics.csv", index=False
    )

    if selected_estimator is not None and hasattr(selected_estimator, "feature_importances_"):
        pd.DataFrame(
            {
                "feature": FEATURE_COLUMNS,
                "importance": selected_estimator.feature_importances_,
            }
        ).sort_values("importance", ascending=False).to_csv(
            output_path / "feature_importance.csv", index=False
        )


def _evaluate_recursive_holdout(
    sales: pd.DataFrame,
    unmet_demand: pd.DataFrame | None = None,
    *,
    shops: pd.DataFrame | None = None,
    products: pd.DataFrame | None = None,
    horizons: tuple[int, ...] = SUPPORTED_HORIZONS,
    test_fraction: float = 0.2,
) -> dict:
    """Compare baseline and tree models on a chronological recursive holdout."""
    horizons = tuple(sorted(set(horizons)))
    if not horizons or any(horizon not in SUPPORTED_HORIZONS for horizon in horizons):
        raise ValueError(f"Horizons must be selected from {SUPPORTED_HORIZONS}")
    if not 0 < test_fraction < 0.5:
        raise ValueError("test_fraction must be between 0 and 0.5")

    daily = _daily_targets(sales, unmet_demand)
    features = build_feature_frame(
        sales, unmet_demand, shops=shops, products=products
    )
    dates = sorted(pd.Timestamp(day) for day in daily["sale_date"].dropna().unique())
    split_index = int(len(dates) * (1 - test_fraction))
    if split_index < 14 or split_index >= len(dates):
        raise ValueError("Not enough dates for chronological training and test splits")
    cutoff = dates[split_index]
    test_dates = dates[split_index:split_index + max(horizons)]
    if len(test_dates) < max(horizons):
        raise ValueError("The test period is shorter than the requested forecast horizon")

    training = features.loc[features["sale_date"] < cutoff]
    if len(training) < 30:
        raise ValueError("Not enough leakage-safe training rows")
    x_train = training[FEATURE_COLUMNS].astype(float)
    y_train = training["target"].astype(float)
    estimators = build_estimators()
    for estimator in estimators.values():
        estimator.fit(x_train.to_numpy(), y_train.to_numpy())

    initial_histories = {}
    for shop_product_id, group in daily.loc[daily["sale_date"] < cutoff].groupby(
        "shop_product_id", sort=False
    ):
        initial_histories[shop_product_id] = {
            "shop_id": int(group["shop_id"].iloc[0]),
            "canonical_product_id": int(group["canonical_product_id"].iloc[0]),
            "demand": group["demand_target"].astype(float).tolist(),
            "unmet": group["recorded_unmet"].astype(float).tolist(),
            "rows": group,
            "size_factor": 1.0,
            "category_code": 0,
        }
    if shops is not None and {"shop_id", "size_tier"}.issubset(shops.columns):
        factors = {"small": 0.7, "medium": 1.0, "large": 1.3}
        shop_factors = shops.set_index("shop_id")["size_tier"].map(factors)
        for item in initial_histories.values():
            item["size_factor"] = float(shop_factors.get(item["shop_id"], 1.0))
    if products is not None and {"shop_product_id", "category"}.issubset(products.columns):
        categories = sorted(products["category"].dropna().astype(str).unique())
        category_codes = {name: index + 1 for index, name in enumerate(categories)}
        for row in products[["shop_product_id", "category"]].to_dict("records"):
            if row["shop_product_id"] in initial_histories:
                initial_histories[row["shop_product_id"]]["category_code"] = category_codes.get(
                    row["category"], 0
                )

    histories = {
        method: {
            product_id: {
                **item,
                "demand": list(item["demand"]),
                "unmet": list(item["unmet"]),
            }
            for product_id, item in initial_histories.items()
        }
        for method in ["moving_average", *estimators]
    }
    actual_lookup = {
        (row["shop_product_id"], row["sale_date"]): row
        for row in daily.loc[daily["sale_date"].isin(test_dates)].to_dict("records")
    }
    prediction_records = {
        horizon: {method: [] for method in histories}
        for horizon in horizons
    }

    for step, forecast_date in enumerate(test_dates, start=1):
        model_rows = []
        model_product_ids = []
        for product_id, item in initial_histories.items():
            history = histories["moving_average"][product_id]
            if not history["demand"]:
                continue
            future_row = actual_lookup.get((product_id, forecast_date))
            local_event = bool(future_row and future_row["is_local_event"])
            model_rows.append(
                features_from_history(
                    history["demand"],
                    history["unmet"],
                    forecast_date.date(),
                    shop_id=history["shop_id"],
                    canonical_product_id=history["canonical_product_id"],
                    shop_size_factor=history["size_factor"],
                    category_code=history["category_code"],
                    is_local_event=local_event,
                )
            )
            model_product_ids.append(product_id)

        model_predictions = {}
        product_positions = {
            product_id: position
            for position, product_id in enumerate(model_product_ids)
        }
        if model_rows:
            batch = np.asarray(model_rows, dtype=float)
            for name, estimator in estimators.items():
                model_predictions[name] = np.maximum(0, estimator.predict(batch))

        for product_id, item in initial_histories.items():
            actual_row = actual_lookup.get((product_id, forecast_date))
            if actual_row is None:
                continue
            actual = float(actual_row["demand_target"])
            group_rows = daily.loc[
                (daily["shop_product_id"] == product_id)
                & (daily["sale_date"] < forecast_date)
            ].tail(14)
            previous_average = float(group_rows["demand_target"].tail(7).mean())
            is_spike = actual > max(1.0, previous_average * 1.5)
            for horizon in horizons:
                if step <= horizon:
                    methods = ["moving_average", *estimators]
                    for method in methods:
                        if method == "moving_average":
                            predicted = float(np.mean(histories[method][product_id]["demand"][-7:]))
                        else:
                            position = product_positions[product_id]
                            predicted = float(model_predictions[method][position])
                        prediction_records[horizon][method].append(
                            {
                                "shop_id": int(actual_row["shop_id"]),
                                "shop_product_id": int(product_id),
                                "canonical_product_id": int(actual_row["canonical_product_id"]),
                                "forecast_date": forecast_date.date().isoformat(),
                                "actual": actual,
                                "predicted": max(0.0, predicted),
                                "is_demand_spike": is_spike,
                            }
                        )

        for product_id in model_product_ids:
            actual_row = actual_lookup.get((product_id, forecast_date))
            for method in histories:
                item = histories[method][product_id]
                if method == "moving_average":
                    prediction = float(np.mean(item["demand"][-7:]))
                else:
                    position = product_positions[product_id]
                    prediction = float(model_predictions[method][position])
                item["demand"].append(max(0.0, prediction))
                item["unmet"].append(0.0)
                if actual_row is None:
                    continue

    report = {
        "cutoff_date": cutoff.date().isoformat(),
        "training_rows": int(len(training)),
        "test_horizon_dates": len(test_dates),
        "target_definition": (
            "Observed sales plus explicitly recorded unmet demand; this is a "
            "lower-bound demand target when merchants do not record every missed sale."
        ),
        "metrics": {},
        "per_shop": {},
        "per_product": {},
        "predictions": {},
        "estimators": estimators,
    }
    for horizon in horizons:
        report["metrics"][str(horizon)] = {}
        report["per_shop"][str(horizon)] = {}
        report["per_product"][str(horizon)] = {}
        report["predictions"][str(horizon)] = {}
        for method, records in prediction_records[horizon].items():
            report["metrics"][str(horizon)][method] = _metrics(records)
            report["per_shop"][str(horizon)][method] = _records_by_group(
                records, "shop_id"
            )
            report["per_product"][str(horizon)][method] = _records_by_group(
                records, "canonical_product_id"
            )
            report["predictions"][str(horizon)][method] = records

    selection_horizon = 7 if 7 in horizons else horizons[0]
    report["selection_horizon_days"] = selection_horizon
    report["selected_method"] = min(
        report["metrics"][str(selection_horizon)],
        key=lambda method: report["metrics"][str(selection_horizon)][method]["mae"]
        if report["metrics"][str(selection_horizon)][method]["mae"] is not None
        else float("inf"),
    )
    return report


def evaluate_forecasters(
    sales: pd.DataFrame,
    unmet_demand: pd.DataFrame | None = None,
    *,
    shops: pd.DataFrame | None = None,
    products: pd.DataFrame | None = None,
    horizons: tuple[int, ...] = SUPPORTED_HORIZONS,
    test_fraction: float = 0.2,
    validation_fraction: float = 0.2,
) -> dict:
    """Select on a chronological validation window and report a later test window."""
    if not 0 < test_fraction < 0.5:
        raise ValueError("test_fraction must be between 0 and 0.5")
    if (
        not 0 < validation_fraction < 0.5
        or test_fraction + validation_fraction >= 0.5
    ):
        raise ValueError(
            "validation_fraction must be positive and leave at least half the dates for training"
        )
    validation = _evaluate_recursive_holdout(
        sales,
        unmet_demand,
        shops=shops,
        products=products,
        horizons=horizons,
        test_fraction=test_fraction + validation_fraction,
    )
    test = _evaluate_recursive_holdout(
        sales,
        unmet_demand,
        shops=shops,
        products=products,
        horizons=horizons,
        test_fraction=test_fraction,
    )
    selection_horizon = 7 if "7" in test["metrics"] else min(
        int(value) for value in test["metrics"]
    )
    validation_scores = validation["metrics"][str(selection_horizon)]
    selected_method = min(
        validation_scores,
        key=lambda method: (
            validation_scores[method]["mae"]
            if validation_scores[method]["mae"] is not None
            else float("inf")
        ),
    )
    test["validation_cutoff_date"] = validation["cutoff_date"]
    test["validation_horizon_dates"] = validation["test_horizon_dates"]
    test["validation_training_rows"] = validation["training_rows"]
    test["validation_metrics"] = validation["metrics"]
    test["selection_horizon_days"] = selection_horizon
    test["selected_method"] = selected_method
    test["test_fraction"] = test_fraction
    test["validation_fraction"] = validation_fraction
    return test


def train_and_evaluate(
    sales: pd.DataFrame,
    unmet_demand: pd.DataFrame | None = None,
    *,
    shops: pd.DataFrame | None = None,
    products: pd.DataFrame | None = None,
    horizons: tuple[int, ...] = SUPPORTED_HORIZONS,
    output_dir: str | Path = "artifacts/models",
) -> dict:
    """Evaluate chronologically, then fit the chosen deployable model on all history."""
    report = evaluate_forecasters(
        sales,
        unmet_demand,
        shops=shops,
        products=products,
        horizons=horizons,
    )
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    selected = report["selected_method"]
    model_filename = None

    if selected in {"random_forest", "xgboost"}:
        features = build_feature_frame(
            sales, unmet_demand, shops=shops, products=products
        )
        model = report["estimators"][selected]
        model.fit(
            features[FEATURE_COLUMNS].astype(float).to_numpy(),
            features["target"].astype(float).to_numpy(),
        )
        if selected == "xgboost":
            model_filename = f"{selected}.json"
            model.save_model(output_path / model_filename)
        else:
            import joblib

            model_filename = f"{selected}.joblib"
            joblib.dump(model, output_path / model_filename)

    report["model_file"] = model_filename
    provenance_flags = []
    for frame in (sales, unmet_demand):
        if frame is None or frame.empty:
            continue
        if "is_synthetic" not in frame:
            provenance_flags.extend([False] * len(frame))
        else:
            provenance_flags.extend(
                frame["is_synthetic"].map(
                    lambda value: (
                        value is True
                        or str(value).strip().casefold() in {"true", "1", "yes"}
                    )
                ).tolist()
            )
    report["training_data_is_synthetic"] = bool(
        provenance_flags and all(provenance_flags)
    )
    report["contains_synthetic_data"] = any(provenance_flags)
    date_values = []
    if "sale_date" in sales:
        date_values.extend(
            pd.to_datetime(
                sales["sale_date"].astype(str).str.slice(0, 10),
                errors="coerce",
            )
            .dropna()
            .tolist()
        )
    if (
        unmet_demand is not None
        and not unmet_demand.empty
        and "occurred_at" in unmet_demand
    ):
        date_values.extend(
            pd.to_datetime(
                unmet_demand["occurred_at"].astype(str).str.slice(0, 10),
                errors="coerce",
            )
            .dropna()
            .tolist()
        )
    provenance = (
        "no_data"
        if not provenance_flags
        else "synthetic"
        if all(provenance_flags)
        else "mixed_synthetic_merchant"
        if any(provenance_flags)
        else "merchant"
    )
    report["training_data"] = {
        "first_date": min(date_values).date().isoformat() if date_values else None,
        "last_date": max(date_values).date().isoformat() if date_values else None,
        "sales_rows": int(len(sales)),
        "unmet_demand_rows": int(len(unmet_demand)) if unmet_demand is not None else 0,
        "provenance": provenance,
        "is_synthetic": bool(provenance_flags and all(provenance_flags)),
    }
    report["accuracy_warning"] = (
        "Results on synthetic data do not establish real-world forecasting accuracy."
    )
    report["generated_at"] = pd.Timestamp.now(tz="UTC").isoformat()
    report["feature_columns"] = FEATURE_COLUMNS
    serializable = {key: value for key, value in report.items() if key != "estimators"}
    (output_path / "evaluation.json").write_text(
        json.dumps(serializable, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    (output_path / "metadata.json").write_text(
        json.dumps(
            {
                "selected_method": selected,
                "model_file": model_filename,
                "feature_columns": FEATURE_COLUMNS,
                "training_date": pd.Timestamp.now(tz="UTC").isoformat(),
                "evaluation": report["metrics"],
                "validation_metrics": report["validation_metrics"],
                "selection_horizon_days": report["selection_horizon_days"],
                "validation_cutoff_date": report["validation_cutoff_date"],
                "test_cutoff_date": report["cutoff_date"],
                "synthetic_data_warning": report["accuracy_warning"],
                "training_data_is_synthetic": report["training_data_is_synthetic"],
                "contains_synthetic_data": report["contains_synthetic_data"],
                "training_data": report["training_data"],
            },
            indent=2,
            allow_nan=False,
        ),
        encoding="utf-8",
    )
    selected_estimator = report["estimators"].get(selected)
    _write_charts(report, output_path, selected_estimator)
    return serializable
