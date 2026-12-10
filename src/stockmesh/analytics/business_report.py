from datetime import datetime, timezone

from stockmesh.analytics.business_common import metric, product_unit, ratio, utc
from stockmesh.analytics.business_data import Reader, ReportTooBroad, current_custody, execution_data
from stockmesh.analytics.business_demand import compare_outcomes, demand_report, forecast_windows, retail_metric
from stockmesh.analytics.business_finance import finance_report
from stockmesh.analytics.business_inventory import inventory_report
from stockmesh.analytics.business_logistics import logistics_report
from stockmesh.analytics.business_procurement import procurement_report
from stockmesh.analytics.business_recommendations import recommendations
from stockmesh.analytics.business_schemas import BusinessReport, Comparison, Section
from stockmesh.analytics.business_sustainability import sustainability_report
from stockmesh.analytics.business_transactions import handovers, transaction_report
from stockmesh.services.replay_clock import replay_clock


POINT_IN_TIME = {"valuation", "blocked_capital", "fresh_coverage", "expiry_stock", "batch_age",
                 "on_hand", "available", "reserved", "execution_reserved", "in_transit", "held", "incoming",
                 "surplus", "shortage", "dead", "slow"}
SECTIONS = ("finance", "inventory", "demand", "procurement", "logistics", "transactions", "sustainability")
RELATED_SECTIONS = {"sustainability": ("inventory", "logistics", "transactions"),
                    "recommendations": ("inventory", "procurement")}


def _stamp(value):
    if value is None:
        return None
    timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if not isinstance(value, datetime) else value
    return timestamp.replace(tzinfo=timezone.utc) if timestamp.tzinfo is None else timestamp.astimezone(timezone.utc)


def _collect(reader, now, *, actions, section):
    period, filters, shop = reader.period, reader.filters, reader.shop
    requested = set(SECTIONS) if section in (None, "overview") else {section, *RELATED_SECTIONS.get(section, ())}
    products = reader.products()
    if len({product_unit(row) for row in products}) > 250:
        raise ReportTooBroad("Narrow the report to at most 250 canonical product/unit groups")
    result = {}
    retail = reader.retail_totals()
    retail_value = retail_metric(retail["value_paise"], retail["priced"], retail["observations"])
    unmet = reader.unmet() if actions or "demand" in requested else []
    if "inventory" in requested:
        result["inventory"] = inventory_report(products, reader.inventory_activity(), current_custody(reader),
                                               filters, now.date(), period)
    if "demand" in requested:
        history = reader.forecast_history()
        windows = forecast_windows(history, period, filters.horizon, now.date())
        outcomes = reader.forecast_sales({key for key, _ in windows})
        pairs = compare_outcomes(windows, outcomes, unmet, filters.horizon)
        result["demand"] = demand_report(products, reader.sales_totals(), unmet, history, pairs, retail_value, period, filters)
    if requested & {"finance", "procurement", "logistics", "transactions"}:
        lines, snapshots, balances, flows, daily, activity = execution_data(reader)
    else:
        lines, snapshots, balances, flows, daily, activity = [], {}, {}, {}, {}, None
    events, approvals = activity if activity else ({}, {})
    verified = handovers(events)
    if "finance" in requested:
        result["finance"] = finance_report(lines, snapshots, balances, flows, daily, events, period, filters, shop, retail_value)
    if "procurement" in requested:
        result["procurement"] = procurement_report(lines, snapshots, verified, events, period, filters, shop)
    if "logistics" in requested:
        result["logistics"] = logistics_report(lines, snapshots, verified, flows, period, shop)
    if "transactions" in requested:
        result["transactions"] = transaction_report(lines, events, approvals, balances, period, filters, shop)
    if "sustainability" in requested:
        full_plan = bool(filters.transaction_id in snapshots and {row["line_id"] for row in lines if not row["voided"]}
                         == set(snapshots[filters.transaction_id].get("shipment_by_id", {})))
        result["sustainability"] = sustainability_report(
            result["inventory"], result["transactions"], result["logistics"], filters, shop, full_plan,
        )
    overview_keys = {
        "valuation", "fresh_coverage", "completed_transfers", "redistributed", "capital_recovered",
        "procurement_savings", "logistics_savings", "waste", "waste_events", "demand_fulfilment", "outstanding",
    }
    sections = [result[key] for key in SECTIONS if key in result]
    if section in (None, "overview"):
        shop_count = reader.rows("SELECT COUNT(*) AS total FROM shops")[0]["total"] if (
            shop is None and not (filters.category or filters.product_id)
        ) else len({product["shop_id"] for product in products})
        overview = Section(name="overview", metrics=[
            metric("businesses", "Participating businesses", shop_count, "count", "current", "shops",
                   "Businesses in scope; product/category filters restrict the count to matching shop products.", observed=shop_count),
            *[item for block in sections if block.name != "sustainability" for item in block.metrics if item.key in overview_keys],
        ])
        sections.insert(0, overview)
    source = set()
    if retail["synthetic"] or any(row["synthetic"] for row in unmet) or any(
        row["provenance"] in {"synthetic", "mixed_synthetic_merchant"} or row["name"].startswith("[SYNTHETIC") for row in products
    ) or any(terms.get("shipment_by_id", {}).get(line["line_id"], {}).get("demo_only") for line in lines
             if (terms := snapshots.get(line["transaction_id"]))):
        source.add("includes_synthetic_data")
    if retail["merchant"] or any(row["merchant"] for row in unmet):
        source.add("includes_merchant_observations")
    if any(flows.values()) or balances:
        source.add("phase_5_simulated_payment_confirmations")
    for block in sections:
        for item in block.metrics:
            if item.key not in POINT_IN_TIME and item.key != "businesses":
                item.period = period
    recs = recommendations(result["inventory"], unmet, lines, snapshots, result["procurement"]) if actions else []
    return sections, recs, products, sorted(source)


def _compare(sections, previous_sections, previous, *, incomplete_day):
    for section, baseline in zip(sections, previous_sections):
        indexed = {(item.key, item.product_id, item.unit, item.cohort_unit): item for item in baseline.metrics}
        for item in section.metrics:
            if item.period is None:
                continue
            other = indexed.get((item.key, item.product_id, item.unit, item.cohort_unit))
            comparable = (
                item.value is not None and item.coverage.observed > 0 and other is not None
                and other.value is not None and other.coverage.observed > 0
            )
            difference = item.value - other.value if comparable and not incomplete_day else None
            item.comparison = Comparison(
                period=previous, previous_value=other.value if comparable else None, delta=difference,
                relative_change=ratio(difference, other.value) if difference is not None and other.value > 0 else None,
                note=("Current window contains an open UTC day" if incomplete_day else
                      "Descriptive difference between equal-length UTC periods") if comparable else
                "No adequately observed, like-for-like previous metric",
            )


def business_report(db, filters, *, shop_scope=None, section=None, slow_only=False):
    clock = replay_clock.get()
    now = clock.now().astimezone(timezone.utc) if clock else datetime.now(timezone.utc)
    period = filters.period
    shop = shop_scope if shop_scope is not None else filters.shop_id
    if filters.independent_distance_m is not None and shop is not None:
        raise ValueError("Network authorization is required for a whole-group distance comparison")
    with db.connection() as connection:
        # Every aggregate and detail page sees one committed state.
        db.execute(connection, "BEGIN" if db.is_sqlite else "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        reader = Reader(db, connection, filters, period, shop)
        sections, recs, products, provenance = _collect(reader, now, section=section, actions=section in {None, "recommendations"})
        if filters.compare_previous:
            previous = period.previous()
            old = Reader(db, connection, filters, previous, shop)
            previous_sections, _, _, previous_source = _collect(old, now, section=section, actions=False)
            if provenance != previous_source:
                # A synthetic/operational change invalidates an automatic improvement comparison.
                for block in previous_sections:
                    for item in block.metrics:
                        item.value = None
            _compare(sections, previous_sections, previous, incomplete_day=period.end == now.date())
    limit, offset = filters.limit, filters.offset
    sections = [item for item in sections if section in (None, item.name)]
    for item in sections:
        if slow_only and item.name == "inventory":
            item.records = [row for row in item.records if row.values.get("stock_class") in {"slow", "dead"}]
            item.metrics = [row for row in item.metrics if row.key in {"slow", "dead", "blocked_capital"}]
        item.has_more = max(len(item.records), len(item.trends)) > offset + limit
        item.records = item.records[offset:offset + limit]
        item.trends = item.trends[offset:offset + limit]
    return BusinessReport(
        scope="shop" if shop is not None else "network", shop_id=shop, filters=filters, period=period, generated_at=now,
        latest_forecast_at=max((utc(row["captured_epoch"] / 1000) for row in products if row["captured_epoch"] is not None), default=None),
        latest_inventory_at=max((_stamp(row["updated_at"]) for row in products if row["updated_at"] is not None), default=None),
        data_provenance=provenance or ["no_source_label_available"], sections=sections, recommendations=recs[offset:offset + limit],
        has_more_recommendations=len(recs) > offset + limit,
        assumptions=[
            "Selected reporting windows use inclusive UTC calendar dates. Current stock and freshness are as of report generation.",
            "Supplier and transaction filters scope execution metrics. Product, shop and category filters also apply to inventory and demand.",
            "Ledger amounts are integer paise. Projected comparisons and catalogue-valued stock use explicit proxies.",
            "A transaction group can contain multiple shipment lines. Network B2B product value is a single internal transfer, not external sales.",
        ],
    )
