import csv
import io


_CSV_FIELDS = [
    "shop_id",
    "shop_name",
    "shop_product_id",
    "canonical_product_id",
    "product_name",
    "product_category",
    "unit",
    "as_of_date",
    "forecast_method",
    "forecast_confidence",
    "forecast_horizon_days",
    "protection_period_days",
    "predicted_demand",
    "current_stock",
    "reserved_stock",
    "available_stock",
    "confirmed_incoming_stock",
    "overdue_purchase_stock",
    "outstanding_backorders",
    "safety_stock",
    "target_inventory",
    "inventory_position",
    "shortage",
    "surplus",
    "transferable_surplus",
    "transfer_recommendation_status",
    "actionable",
    "non_actionable_reasons",
    "forecast_freshness",
    "data_age_days",
    "data_provenance",
    "unmet_demand",
]


def analysis_csv(report: dict) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=_CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for product in report.get("products", []):
        row = dict(product)
        row["predicted_demand"] = sum(
            float(day["predicted_demand"]) for day in product.get("daily_forecast", [])
        )
        writer.writerow(row)
    return output.getvalue().encode("utf-8")
