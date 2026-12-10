from collections import defaultdict
from datetime import datetime, time, timedelta, timezone

from stockmesh.analytics.business_common import ZERO, as_date, bucket, metric, number, product_unit, ratio, trend
from stockmesh.analytics.business_schemas import ReportRecord, Section


def forecast_windows(forecasts, period, horizon, today):
    eligible = {}
    # Each product/window contributes once, using the last eligible saved forecast.
    for row in forecasts:
        origin = as_date(row["as_of_date"])
        first = origin + timedelta(days=1)
        last = origin + timedelta(days=horizon)
        if first < period.start or last > period.end or last >= today or row["data_freshness"] != "fresh":
            continue
        generated = forecast_timestamp(row["generated_at"])
        if generated > datetime.combine(first, time.min, tzinfo=timezone.utc) or generated.date() < origin:
            continue
        key = row["shop_product_id"], first
        order = generated, row["forecast_id"]
        if key not in eligible or order > eligible[key][0]:
            eligible[key] = (order, number(row["predicted_demand"]))
    return {key: outcome[1] for key, outcome in eligible.items()}


def forecast_timestamp(value):
    timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return timestamp.astimezone(timezone.utc) if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)


def compare_outcomes(eligible, sales, unmet, horizon):
    observed = {(row["shop_product_id"], as_date(row["sale_date"])): number(row["quantity_sold"]) for row in sales}
    missed = {(row["shop_product_id"], as_date(row["day"])): number(row["unmet"]) for row in unmet}
    for (product, first), predicted in eligible.items():
        days = [(product, first + timedelta(days=offset)) for offset in range(horizon)]
        actual = sum((observed[day] + missed.get(day, ZERO) for day in days), ZERO) if all(
            day in observed for day in days
        ) else None
        yield product, first, predicted, actual


def forecast_pairs(forecasts, sales, unmet, period, horizon, today):
    yield from compare_outcomes(forecast_windows(forecasts, period, horizon, today), sales, unmet, horizon)


def error_metrics(pairs):
    if not pairs:
        return dict.fromkeys(("mae", "rmse", "wape", "bias"))
    errors = [estimate - actual for estimate, actual in pairs]
    actual_total = sum(actual for _, actual in pairs)
    absolute = sum(abs(error) for error in errors)
    return {
        "mae": absolute / len(errors),
        "rmse": (sum(error * error for error in errors) / len(errors)).sqrt(),
        "wape": ratio(absolute, actual_total),
        "bias": ratio(sum(errors), actual_total),
    }


def retail_metric(retail, priced, total_sales):
    return metric("retail_sales_value", "Recorded retail sales", retail if priced else None, "paise", "recorded",
                  "historical_sales", "Sum of recorded sales amounts. Product cost and downstream attribution are separate.",
                  observed=priced, eligible=total_sales, observation="sales rows", partial=priced < total_sales)


def demand_report(products, sales, unmet, forecasts, pairs, retail, period, filters):
    identities = {row["shop_product_id"]: product_unit(row) for row in products}
    names = {row["canonical_product_id"]: row["standard_name"] for row in products}
    daily_sales, daily_unmet, daily_predictions = defaultdict(list), defaultdict(list), defaultdict(list)
    groups, errors, eligible = defaultdict(list), defaultdict(list), defaultdict(int)
    for row in sales:
        day = as_date(row["sale_date"])
        key = product_unit(row)
        if key:
            daily_sales[key].append((day, number(row["quantity_sold"])))
    for row in unmet:
        key = identities.get(row["shop_product_id"])
        if key:
            daily_unmet[key].append((as_date(row["day"]), number(row["unmet"])))
            groups[key].append(row)
    latest = {}
    for row in forecasts:
        issued = forecast_timestamp(row["generated_at"])
        day = issued.date()
        record = row["shop_product_id"], day
        current = latest.get(record)
        if (period.start <= day <= period.end and row["data_freshness"] == "fresh"
                and (current is None or (issued, row["forecast_id"]) > (current[0], current[1]["forecast_id"]))):
            latest[record] = issued, row
    for (shop_product, day), (_, row) in latest.items():
        key = identities.get(shop_product)
        if key:
            daily_predictions[key].append((day, number(row["predicted_demand"])))
    for shop_product, _, predicted, actual in pairs:
        key = identities.get(shop_product)
        if key:
            eligible[key] += 1
            if actual is not None:
                errors[key].append((predicted, actual))

    metrics = [
        retail,
        metric("stockout_events", "Recorded out-of-stock events", sum(row["stockouts"] for row in unmet), "events", "recorded",
               "unmet_demand", "Count of events explicitly marked out_of_stock in the selected product records.",
               observed=sum(row["events"] for row in unmet)),
        metric("stockout_duration", "Observed stockout duration", None, "hours", "recorded", "unmet_demand",
               "Duration requires a verified start and replenishment interval.",
               reason="Point-in-time unmet observations do not measure how long a shelf was empty"),
    ]
    records, trends = [], []
    for key in sorted(set(daily_sales) | set(groups) | set(eligible) | set(daily_predictions)):
        product, unit = key
        requested = sum((number(row["requested"]) for row in groups[key]), ZERO)
        fulfilled = sum((number(row["fulfilled"]) for row in groups[key]), ZERO)
        fulfillment = ratio(fulfilled, requested)
        metrics.extend([
            metric("demand_fulfilment", "Fulfilment of recorded unmet-event requests", fulfillment, "ratio", "recorded",
                   "unmet_demand", "Fulfilled ÷ requested within recorded unmet-demand events. Fully served sales are outside this cohort.",
                   observed=sum(row["events"] for row in groups[key]), product_id=product, cohort_unit=unit,
                   reason=None if requested else "No recorded requested quantities"),
            metric("unmet_quantity", "Recorded unmet demand", sum((value for _, value in daily_unmet[key]), ZERO)
                   if groups[key] else None, unit, "recorded", "unmet_demand", "Sum of recorded unmet quantity.",
                   observed=len(groups[key]), product_id=product),
        ])
        accuracy = error_metrics(errors[key])
        for name, description in (("mae", "Mean absolute error"), ("rmse", "Root mean squared error"),
                                  ("wape", "Weighted absolute percentage error"), ("bias", "Signed forecast bias")):
            metrics.append(metric(
                f"forecast_{name}", description, accuracy[name], "ratio" if name in ("wape", "bias") else unit,
                "estimated", ("forecasts", "historical_sales", "unmet_demand"),
                "Forecast issued by window start versus complete daily sales plus expressly recorded unmet demand. Overlapping windows may reuse outcome days.",
                observed=len(errors[key]), eligible=eligible[key], observation="product forecast windows",
                product_id=product, cohort_unit=unit, partial=len(errors[key]) < eligible[key],
                reason=("No complete leakage-eligible windows or the observed denominator is zero"
                        if accuracy[name] is None else None),
            ))
        for field, label, values, provenance in (
            ("sales_trend", "Observed sales", daily_sales[key], "historical_sales"),
            ("unmet_trend", "Recorded unmet demand", daily_unmet[key], "unmet_demand"),
            ("forecast_trend", "Mean saved demand forecast by issue date", daily_predictions[key], "forecasts"),
        ):
            if values:
                if field == "forecast_trend":
                    # Do not accumulate overlapping forecast horizons as if they were sales.
                    grouped = defaultdict(list)
                    for day, value in values:
                        grouped[bucket(day, filters.interval)].append(value)
                    values = [(max(day, period.start), sum(items, ZERO) / len(items)) for day, items in grouped.items()]
                trends.append(trend(field, f"{names[product]} · {label}", unit, provenance, values,
                                    period, filters.interval, product_id=product))
        days_by_shop_product = defaultdict(set)
        for row in groups[key]:
            days_by_shop_product[row["shop_product_id"]].add(row["day"])
        records.append(ReportRecord(label=names[product], values={
            "product_id": product, "quantity_unit": unit, "forecast_horizon_days": filters.horizon,
            "forecast_windows": eligible[key], "evaluated_windows": len(errors[key]),
            "persistent_unmet_shop_products": sum(len(days) >= 2 for days in days_by_shop_product.values()),
        }))
    return Section(name="demand", metrics=metrics, records=records, trends=trends)
