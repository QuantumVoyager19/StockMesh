import math
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

from stockmesh.analytics.inventory import (
    analyze_inventory_position,
    estimate_safety_stock,
)
from stockmesh.analytics.unmet_demand import analyze_unmet_demand
from stockmesh.db.database import Database, PROJECT_ROOT
from stockmesh.forecasting.forecast import SUPPORTED_HORIZONS, forecast_demand
from stockmesh.forecasting.persistence import load_selected_model
from stockmesh.preprocessing.units import is_indivisible_unit
from stockmesh.services.geo_snapshots import record_geo_snapshot
from stockmesh.services.replay_clock import replay_clock


MODEL_DIRECTORY = PROJECT_ROOT / "artifacts" / "models"
_SHOP_SIZE_FACTORS = {"small": 0.7, "medium": 1.0, "large": 1.3}
MAX_DEMAND_DATA_AGE_DAYS = 2


def _number(value) -> float:
    return float(Decimal(str(value or 0)))


def _selected_horizon(requested: int, lead_time_days: int) -> int:
    required = max(requested, lead_time_days)
    for horizon in SUPPORTED_HORIZONS:
        if horizon >= required:
            return horizon
    raise ValueError("Lead time exceeds the maximum supported 30-day forecast horizon")


def _forecast_freshness(last_day: date | None, today: date) -> tuple[int | None, str]:
    if last_day is None:
        return None, "no_history"
    age_days = (today - last_day).days
    if age_days < 0:
        return age_days, "future_dated"
    if age_days > MAX_DEMAND_DATA_AGE_DAYS:
        return age_days, "stale"
    return age_days, "fresh"


def _incoming_purchase_quantities(
    rows,
    *,
    last_day: date,
    expected_by: date,
    today: date,
    forecast_freshness: str,
) -> tuple[float, float]:
    incoming = 0.0
    overdue = 0.0
    for row in rows:
        quantity_remaining = max(
            0.0,
            _number(row["quantity_ordered"]) - _number(row["quantity_received"]),
        )
        expected_date = date.fromisoformat(str(row["expected_at"])[:10])
        if expected_date <= today:
            overdue += quantity_remaining
        elif (
            forecast_freshness == "fresh"
            and last_day < expected_date <= expected_by
        ):
            incoming += quantity_remaining
    return incoming, overdue


def _load_model():
    if not (MODEL_DIRECTORY / "metadata.json").is_file():
        return None, "moving_average"
    model, metadata = load_selected_model(MODEL_DIRECTORY)
    return model, metadata["selected_method"]


def analyze_shop_inventory(
    database: Database,
    shop_id: int,
    *,
    requested_horizon_days: int = 7,
    service_level: float = 0.95,
) -> dict:
    if requested_horizon_days not in SUPPORTED_HORIZONS:
        raise ValueError(f"Horizon must be one of {SUPPORTED_HORIZONS}")
    clock = replay_clock.get()
    today = clock.now().date() if clock else date.today()

    with database.connection() as connection:
        shop = database.execute(
            connection,
            "SELECT shop_id, name, city, latitude, longitude, size_tier "
            "FROM shops WHERE shop_id = ?",
            (shop_id,),
        ).fetchone()
        if shop is None:
            raise ValueError(f"Unknown shop: {shop_id}")
        products = database.execute(
            connection,
            "SELECT sp.shop_product_id, sp.shop_id, sp.canonical_product_id, "
            "sp.raw_name, sp.unit, sp.lead_time_days, sp.reorder_point, "
            "sp.selling_price, sp.procurement_cost, cp.standard_name, cp.category, "
            "i.current_stock, i.reserved_stock, i.outstanding_backorders "
            "FROM shop_products sp "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "JOIN inventory i USING (shop_product_id) "
            "WHERE sp.shop_id = ? ORDER BY sp.shop_product_id",
            (shop_id,),
        ).fetchall()
        category_rows = database.execute(
            connection, "SELECT DISTINCT category FROM canonical_products ORDER BY category"
        ).fetchall()
        category_codes = {
            row["category"]: index + 1 for index, row in enumerate(category_rows)
        }
        event_rows = database.execute(
            connection,
            "SELECT event_date FROM event_calendar WHERE shop_id = ?",
            (shop_id,),
        ).fetchall()
        product_rows = list(products)

    model, method = (None, "moving_average") if clock else _load_model()
    analyses = []
    for product in product_rows:
        product_id = product["shop_product_id"]
        with database.connection() as connection:
            sales = database.execute(
                connection,
                "SELECT sale_date, quantity_sold, is_local_event, is_synthetic "
                "FROM historical_sales WHERE shop_product_id = ? ORDER BY sale_date",
                (product_id,),
            ).fetchall()
            unmet_rows = database.execute(
                connection,
                "SELECT occurred_at, unmet_quantity, is_synthetic FROM unmet_demand "
                "WHERE shop_product_id = ? ORDER BY occurred_at",
                (product_id,),
            ).fetchall()
            incoming_rows = database.execute(
                connection,
                "SELECT quantity_ordered, quantity_received, expected_at "
                "FROM incoming_purchases WHERE shop_product_id = ? "
                "AND status = 'confirmed'",
                (product_id,),
            ).fetchall()

        unmet_by_date = {}
        for event in unmet_rows:
            event_date = str(event["occurred_at"])[:10]
            unmet_by_date[event_date] = (
                unmet_by_date.get(event_date, 0.0) + _number(event["unmet_quantity"])
            )
        history_by_date = {
            str(sale["sale_date"]): {
                "sale_date": str(sale["sale_date"]),
                "demand_target": _number(sale["quantity_sold"]),
                "recorded_unmet": 0.0,
            }
            for sale in sales
        }
        for event_date, unmet_quantity in unmet_by_date.items():
            row = history_by_date.setdefault(
                event_date,
                {
                    "sale_date": event_date,
                    "demand_target": 0.0,
                    "recorded_unmet": 0.0,
                },
            )
            row["recorded_unmet"] += unmet_quantity
            row["demand_target"] += unmet_quantity
        history_rows = sorted(
            history_by_date.values(), key=lambda row: row["sale_date"]
        )
        history = pd.DataFrame(
            history_rows, columns=["sale_date", "demand_target", "recorded_unmet"]
        )
        last_day = (
            date.fromisoformat(str(history_rows[-1]["sale_date"]))
            if history_rows
            else today
        )
        data_age_days, forecast_freshness = _forecast_freshness(
            last_day if history_rows else None,
            today,
        )
        lead_time = int(product["lead_time_days"])
        horizon = _selected_horizon(requested_horizon_days, lead_time)
        event_dates = {
            date.fromisoformat(str(row["event_date"]))
            for row in event_rows
            if last_day < date.fromisoformat(str(row["event_date"]))
            <= last_day + timedelta(days=horizon)
        }
        forecast = forecast_demand(
            history,
            horizon,
            model=model,
            model_name=method,
            shop_id=shop_id,
            canonical_product_id=int(product["canonical_product_id"]),
            shop_size_factor=_SHOP_SIZE_FACTORS.get(shop["size_tier"], 1.0),
            category_code=category_codes.get(product["category"], 0),
            event_dates=event_dates,
        )
        if clock and clock.forecast_multiplier != 1:
            forecast["predicted_demand"] *= clock.forecast_multiplier
            for day_forecast in forecast["daily"]:
                day_forecast["predicted_demand"] *= clock.forecast_multiplier
        demand_history = history["demand_target"].astype(float).tolist()
        synthetic_flags = [
            str(sale["is_synthetic"]).strip().casefold() in {"true", "1", "yes"}
            for sale in sales
        ]
        synthetic_flags.extend(
            str(event["is_synthetic"]).strip().casefold() in {"true", "1", "yes"}
            for event in unmet_rows
        )
        if not synthetic_flags:
            data_provenance = "no_data"
        elif all(synthetic_flags):
            data_provenance = "synthetic"
        elif any(synthetic_flags):
            data_provenance = "mixed_synthetic_merchant"
        else:
            data_provenance = "merchant"
        if len(demand_history) < 14:
            data_quality_flag = "low_history"
        elif data_provenance == "synthetic":
            data_quality_flag = "synthetic_sample"
        elif data_provenance == "mixed_synthetic_merchant":
            data_quality_flag = "mixed_synthetic_merchant"
        else:
            data_quality_flag = "merchant_history"
        latitude = (
            _number(shop["latitude"]) if shop["latitude"] is not None else None
        )
        longitude = (
            _number(shop["longitude"]) if shop["longitude"] is not None else None
        )
        non_actionable_reasons = []
        if forecast_freshness != "fresh":
            non_actionable_reasons.append(forecast_freshness)
        if (
            latitude is None
            or longitude is None
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            non_actionable_reasons.append("missing_or_invalid_coordinates")
        if not str(product["unit"]).strip():
            non_actionable_reasons.append("missing_or_invalid_unit")
        unit_cost = _number(product["procurement_cost"])
        selling_price = _number(product["selling_price"])
        if any(
            not math.isfinite(value) or value < 0
            for value in (unit_cost, selling_price)
        ):
            non_actionable_reasons.append("invalid_pricing")
        current_stock = _number(product["current_stock"])
        reserved_stock = _number(product["reserved_stock"])
        backorders = _number(product["outstanding_backorders"])
        if (
            any(
                not math.isfinite(value) or value < 0
                for value in (current_stock, reserved_stock, backorders)
            )
            or reserved_stock > current_stock
        ):
            non_actionable_reasons.append("invalid_inventory_snapshot")
        recommendation_actionable = not non_actionable_reasons
        safety = estimate_safety_stock(
            demand_history,
            lead_time,
            service_level=service_level,
        )
        protection_days = forecast["forecast_horizon_days"]
        expected_by = last_day + timedelta(days=protection_days)
        confirmed_incoming, overdue_purchase_stock = _incoming_purchase_quantities(
            incoming_rows,
            last_day=last_day,
            expected_by=expected_by,
            today=today,
            forecast_freshness=forecast_freshness,
        )
        position = analyze_inventory_position(
            current_stock=current_stock,
            reserved_stock=reserved_stock,
            confirmed_incoming_stock=confirmed_incoming,
            outstanding_backorders=backorders,
            predicted_demand=forecast["predicted_demand"],
            safety_stock=safety["safety_stock"],
            forecast_horizon_days=protection_days,
            protection_period_days=protection_days,
            indivisible_unit=is_indivisible_unit(product["unit"]),
            transfer_allowed=forecast_freshness == "fresh",
        )
        unmet_30_day = sum(
            _number(row["unmet_quantity"])
            for row in unmet_rows
            if last_day - timedelta(days=29) <= date.fromisoformat(str(row["occurred_at"])[:10]) <= last_day
        )
        analyses.append(
            {
                **position,
                "shop_id": shop_id,
                "shop_name": shop["name"],
                "city": shop["city"],
                "shop_product_id": product_id,
                "canonical_product_id": product["canonical_product_id"],
                "product_name": product["standard_name"],
                "product_category": product["category"],
                "unit": product["unit"],
                "selling_price": _number(product["selling_price"]),
                "procurement_cost": _number(product["procurement_cost"]),
                "replenishment_lead_time": lead_time,
                "overdue_purchase_stock": overdue_purchase_stock,
                "latitude": latitude,
                "longitude": longitude,
                "unmet_demand": float(unmet_30_day),
                "forecast_method": forecast["method"],
                "forecast_confidence": forecast["confidence"],
                "daily_forecast": forecast["daily"],
                "safety_stock_confidence": safety["confidence"],
                "data_quality_flag": data_quality_flag,
                "data_provenance": data_provenance,
                "data_age_days": data_age_days,
                "forecast_freshness": forecast_freshness,
                "freshness_threshold_days": MAX_DEMAND_DATA_AGE_DAYS,
                "transfer_recommendation_status": (
                    f"blocked_{non_actionable_reasons[0]}"
                    if non_actionable_reasons
                    else "available"
                    if position["transferable_surplus"] > 0
                    else "no_transferable_surplus"
                ),
                "actionable": recommendation_actionable,
                "non_actionable_reasons": non_actionable_reasons,
                "as_of_date": last_day.isoformat(),
            }
        )

    summary = {
        "shop_id": shop_id,
        "shop_name": shop["name"],
        "city": shop["city"],
        "as_of_date": max(
            (item["as_of_date"] for item in analyses), default=today.isoformat()
        ),
        "requested_horizon_days": requested_horizon_days,
        "total_products": len(analyses),
        "shortage_products": sum(item["shortage"] > 0 for item in analyses),
        "surplus_products": sum(item["surplus"] > 0 for item in analyses),
        "stale_forecast_products": sum(
            item["forecast_freshness"] != "fresh" for item in analyses
        ),
        "total_transferable_surplus": sum(
            item["transferable_surplus"] for item in analyses
        ),
        "total_shortage": sum(item["shortage"] for item in analyses),
        "products": analyses,
    }
    return summary


def analyze_network_inventory(
    database: Database,
    *,
    requested_horizon_days: int = 7,
    service_level: float = 0.95,
    shop_ids: frozenset[int] | None = None,
) -> dict:
    with database.connection() as connection:
        shops = database.execute(
            connection, "SELECT shop_id FROM shops ORDER BY shop_id"
        ).fetchall()
    reports = [
        analyze_shop_inventory(
            database,
            int(shop["shop_id"]),
            requested_horizon_days=requested_horizon_days,
            service_level=service_level,
        )
        for shop in shops
        if shop_ids is None or shop["shop_id"] in shop_ids
    ]
    by_product = {}
    recommendations = []
    recommendation_fields = (
        "shop_id",
        "shop_name",
        "city",
        "latitude",
        "longitude",
        "shop_product_id",
        "canonical_product_id",
        "product_name",
        "product_category",
        "unit",
        "current_stock",
        "reserved_stock",
        "available_stock",
        "confirmed_incoming_stock",
        "overdue_purchase_stock",
        "outstanding_backorders",
        "procurement_cost",
        "selling_price",
        "predicted_demand",
        "forecast_horizon_days",
        "protection_period_days",
        "replenishment_lead_time",
        "safety_stock",
        "target_inventory",
        "inventory_position",
        "surplus",
        "transferable_surplus",
        "shortage",
        "unmet_demand",
        "forecast_method",
        "forecast_confidence",
        "forecast_freshness",
        "data_age_days",
        "freshness_threshold_days",
        "data_quality_flag",
        "data_provenance",
        "transfer_allowed",
        "transfer_recommendation_status",
        "actionable",
        "non_actionable_reasons",
        "as_of_date",
    )
    for report in reports:
        for item in report["products"]:
            recommendation = {
                field: item[field] for field in recommendation_fields
            }
            recommendations.append(recommendation)
            group = by_product.setdefault(
                item["canonical_product_id"],
                {
                    "canonical_product_id": item["canonical_product_id"],
                    "product_name": item["product_name"],
                    "unit": item["unit"],
                    "shops": [],
                    "transferable_surplus": 0.0,
                    "shortage": 0.0,
                    "shop_recommendations": [],
                },
            )
            group["shops"].append(recommendation)
            group["shop_recommendations"].append(recommendation)
            group["transferable_surplus"] += item["transferable_surplus"]
            group["shortage"] += item["shortage"]
    return {
        "shops": reports,
        "products": list(by_product.values()),
        "recommendations": recommendations,
    }


def analyze_shop_unmet_demand(database: Database, shop_id: int) -> dict:
    with database.connection() as connection:
        rows = database.execute(
            connection,
            "SELECT u.shop_id, u.shop_product_id, u.unresolved_product_name, "
            "u.unmet_quantity, "
            "sp.canonical_product_id, cp.standard_name AS product_name, "
            "sp.selling_price, s.city, u.occurred_at "
            "FROM unmet_demand u "
            "LEFT JOIN shop_products sp USING (shop_product_id) "
            "LEFT JOIN canonical_products cp USING (canonical_product_id) "
            "JOIN shops s ON s.shop_id = u.shop_id "
            "WHERE u.shop_id = ? ORDER BY u.occurred_at",
            (shop_id,),
        ).fetchall()
    if not rows:
        return {"shop_id": shop_id, "products": [], "neighborhood": []}
    frame = pd.DataFrame([dict(row) for row in rows])
    summary = analyze_unmet_demand(
        frame[
            [
                "shop_id",
                "shop_product_id",
                "unresolved_product_name",
                "unmet_quantity",
            ]
        ],
        selling_prices={
            row["shop_product_id"]: _number(row["selling_price"])
            for row in rows
            if row["shop_product_id"] is not None
            and row["selling_price"] is not None
        },
    )
    product_details = {
        row["shop_product_id"]: {
            "canonical_product_id": row["canonical_product_id"],
            "product_name": row["product_name"],
        }
        for row in rows
        if row["shop_product_id"] is not None
    }
    products = []
    summary_records = summary.astype(object).where(pd.notna(summary), None)
    for item in summary_records.to_dict("records"):
        products.append(
            {
                **item,
                **product_details.get(item["shop_product_id"], {}),
                "revenue_opportunity_is_estimate": (
                    pd.notna(item["estimated_revenue_opportunity"])
                ),
            }
        )
    neighborhood_summary = (
        frame.groupby(
            ["city", "canonical_product_id", "product_name", "unresolved_product_name"],
            dropna=False,
        )
        .agg(
            event_count=("unmet_quantity", "size"),
            unmet_quantity=("unmet_quantity", "sum"),
        )
        .reset_index()
    )
    neighborhood = (
        neighborhood_summary.astype(object)
        .where(pd.notna(neighborhood_summary), None)
        .to_dict("records")
    )
    return {"shop_id": shop_id, "products": products, "neighborhood": neighborhood}


def refresh_alerts(database: Database, shop_id: int, *, requested_horizon_days: int = 7) -> int:
    clock = replay_clock.get()
    captured = clock.now().astimezone(timezone.utc) if clock else datetime.now(timezone.utc)
    with database.connection() as connection:
        movement_versions = {
            row["shop_product_id"]: row["movement_version"]
            for row in database.execute(
                connection, "SELECT p.shop_product_id, COALESCE(MAX(m.movement_id), 0) AS movement_version "
                "FROM shop_products p LEFT JOIN inventory_movements m USING (shop_product_id) "
                "WHERE p.shop_id = ? GROUP BY p.shop_product_id", (shop_id,),
            ).fetchall()
        }
    report = analyze_shop_inventory(database, shop_id, requested_horizon_days=requested_horizon_days)
    created = 0
    with database.transaction() as connection:
        database.execute(
            connection,
            "UPDATE inventory_alerts SET active = FALSE "
            "WHERE shop_product_id IN "
            "(SELECT shop_product_id FROM shop_products WHERE shop_id = ?) "
            "AND active = TRUE",
            (shop_id,),
        )
        for item in report["products"]:
            record_geo_snapshot(database, connection, item, captured,
                                movement_versions.get(item["shop_product_id"], 0))
            database.execute(
                connection,
                "INSERT INTO forecasts "
                "(shop_product_id, as_of_date, generated_at, horizon_days, "
                "predicted_demand, confidence, forecast_method, data_freshness, "
                "contains_synthetic_data) "
                "VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (shop_product_id, as_of_date, horizon_days, "
                "forecast_method) DO UPDATE SET "
                "generated_at = CURRENT_TIMESTAMP, "
                "predicted_demand = excluded.predicted_demand, "
                "confidence = excluded.confidence, "
                "data_freshness = excluded.data_freshness, "
                "contains_synthetic_data = excluded.contains_synthetic_data",
                (
                    item["shop_product_id"],
                    item["as_of_date"],
                    item["forecast_horizon_days"],
                    item["predicted_demand"],
                    item["forecast_confidence"],
                    item["forecast_method"],
                    item["forecast_freshness"],
                    item["data_provenance"] in {
                        "synthetic",
                        "mixed_synthetic_merchant",
                    },
                ),
            )
            alert_types = []
            if item["forecast_freshness"] != "fresh":
                age = item["data_age_days"]
                if age is None:
                    message = "No sales or unmet-demand history is available for forecasting"
                elif age < 0:
                    message = f"Latest demand data is {-age} days in the future; verify source dates"
                else:
                    message = (
                        f"Latest demand data is {age} days old; refresh sales or unmet-demand "
                        "data before acting on forecasts"
                    )
                alert_types.append(("stale_forecast", message))
            else:
                if item["shortage"] > 0:
                    alert_types.append(("low_stock", f"Projected shortage: {item['shortage']:.3f} {item['unit']}"))
                if item["surplus"] > 0:
                    alert_types.append(("surplus", f"Projected surplus: {item['surplus']:.3f} {item['unit']}"))
                if item["stockout_risk"]:
                    alert_types.append(("stockout_risk", "Inventory position is at or below safety stock"))
            for alert_type, message in alert_types:
                previous = database.execute(
                    connection,
                    "SELECT alert_id FROM inventory_alerts "
                    "WHERE shop_product_id = ? AND alert_type = ? AND as_of_date = ?",
                    (item["shop_product_id"], alert_type, item["as_of_date"]),
                ).fetchone()
                database.execute(
                    connection,
                    "INSERT INTO inventory_alerts "
                    "(shop_product_id, alert_type, as_of_date, message, active) "
                    "VALUES (?, ?, ?, ?, TRUE) "
                    "ON CONFLICT (shop_product_id, alert_type, as_of_date) "
                    "DO UPDATE SET message = excluded.message, active = TRUE",
                    (item["shop_product_id"], alert_type, item["as_of_date"], message),
                )
                if previous is None:
                    created += 1
    return created
